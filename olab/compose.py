# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Render a lab spec and its compose allocation into one self-contained Compose project.

Nothing else in olab knows about Compose. Each kind has a recipe here: its image, what it
adds to its service, the container ports users reach, the peers it waits for and the
component `vars` it translates. Every other var is refused, because on the compose provider
no Ansible role reads it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from olab.allocate import PORT_BLOCK_SIZE, Allocation, Node
from olab.endpoints import GRAFANA_USER, PGADMIN_EMAIL, envelope
from olab.files import write_atomic
from olab.monitoring import (
    JMX_PORT,
    opennms_datasources,
    prometheus_datasource,
    pyroscope_datasource,
    store_datasource,
)
from olab.run import Runner
from olab.secrets import KEYS, ensure_secrets
from olab.spec import (
    Component,
    Spec,
    SpecError,
    check_provider,
    gateway_component,
    routed_cidr,
)
from olab.wiring import derived_vars, peer_address, routes


@dataclass(frozen=True)
class _Init:
    """A bash script run once in the node's image, with the node's volumes.

    It must succeed before the node starts. It is on none of the lab's networks, so it
    names its own `network_mode`. Write `$$` for a literal `$`, as in `_Container`.
    """

    script: str
    network_mode: str
    environment: dict[str, str]


@dataclass(frozen=True)
class _Container:
    """What a recipe adds to the service of one node.

    `fields` are Compose service keys (environment, command, healthcheck, ...).
    `files` maps a container path to its content, mounted from an inline config.
    Compose interpolates `$` in content and fields: write `$$` for a literal one.
    `volumes` maps a volume name, unique within the node, to its container path.
    """

    fields: dict[str, Any]
    files: dict[str, str] = field(default_factory=dict)
    volumes: dict[str, str] = field(default_factory=dict)
    init: _Init | None = None


@dataclass(frozen=True)
class _Recipe:
    # Formatted with the component's version.
    image: str
    container: Callable[[Spec, Allocation, Component, Node], _Container]
    # Container ports published on the host, by the port name the endpoints show.
    ports: dict[str, int] = field(default_factory=dict)
    # Peer roles (see Component.peers) whose services must be up first: healthy when
    # their container has a healthcheck, else started.
    waits_for: tuple[str, ...] = ()
    # Kinds whose every service must be up first, for an order no peer role holds.
    starts_after: tuple[str, ...] = ()
    # The component vars translated on compose, each with the keys of its mapping.
    vars: dict[str, frozenset[str]] = field(default_factory=dict)
    # The rest applies to a bundle only, see `render_bundle`.
    # Container ports a bundle publishes on the same host port, by what answers there.
    bundle_ports: dict[str, int] = field(default_factory=dict)
    # The container directory that holds all of the recipe's `files`, and the directory
    # under the node's own that a bundle mounts there, "" for the node's own.
    config_dir: tuple[str, str] = ("", "")
    # What a bundle changes on the container.
    bundle: Callable[[_Container], _Container] = lambda part: part


def _properties(props: dict[str, Any]) -> str:
    """A Java properties file, one `key=value` per line, as the roles render them."""
    return "".join(f"{key}={value}\n" for key, value in props.items())


def _secret(key: str) -> str:
    """The Compose reference to a secret, which `render_project` puts in `.env`."""
    return f"${{{key.upper()}}}"


def _spec_var(comp: Component, name: str) -> dict[str, str]:
    """The mapping the component var `name` holds in the spec, each value as literal text.

    Compose interpolates `$` anywhere in the document, so each one is doubled.
    """
    return {key: str(value).replace("$", "$$") for key, value in comp.vars.get(name, {}).items()}


def _postgresql(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    return _Container(
        fields={
            "environment": {"POSTGRES_PASSWORD": _secret("postgres_password")},
            # Over TCP: during its first start the image runs a socket-only server that
            # answers pg_isready and then stops again.
            "healthcheck": {
                "test": ["CMD", "pg_isready", "-U", "postgres", "-h", "127.0.0.1"],
                "interval": "2s",
                "timeout": "2s",
                "retries": 30,
            },
        },
        volumes={"data": "/var/lib/postgresql"},
    )


_JVM_CONF = "opennms_jvm_conf"
# The opennms_jvm_conf keys that hold a heap size in MiB.
_HEAP_KEYS = frozenset({"JAVA_HEAP_SIZE", "JAVA_INITIAL_HEAP_SIZE"})

# Stores the database credentials in scv.jce in the etc volume, as the opennms_core role
# does with scvcli on a VM. scvcli reads etc/java.conf, which a fresh etc volume lacks
# until runjava writes it. The passwords travel on stdin, never on a command line.
_SCV_SCRIPT = """set -e
cd /opt/opennms/bin
./runjava -s
printf %s "$$POSTGRES_PASSWORD" | ./scvcli set --from-stdin postgres-admin postgres
printf %s "$$OPENNMS_DATASOURCE_DB_PASSWORD" | ./scvcli set --from-stdin postgres opennms
"""

# Switches off every adapter on the flow queues, as the opennms_core role does for a Core
# whose flows a Sentinel persists: Core and Sentinel share one Kafka consumer group, so a
# Core adapter would take a share of the flows. Edits the packaged file in the etc volume.
_FLOW_ADAPTERS_OFF_SCRIPT = r"""
sed -i -E '/<queue name="(Netflow-5|Netflow-9|IPFIX|SFlow)"/,/<\/queue>/ {
  s/(<adapter [^>]*enabled=")true"/\1false"/
}' /opt/opennms/etc/telemetryd-configuration.xml
"""

# Horizon 37 ships this release of the remote write plugin; Horizon 36 needs the
# download. The opennms_core role no longer downloads it, so this pin stands alone.
_REMOTEWRITE_VERSION = "2.2.0"
# The sha256 of that release's .kar. A version bump changes both.
_REMOTEWRITE_SHA256 = "258e674214d5e13962c899c835b69a710b3b4cc93487544622241b96515cc97e"
_REMOTEWRITE_KAR_URL = (
    "https://github.com/OpenNMS-Plugins/opennms-prometheus-remotewrite-plugin/releases/"
    f"download/v{_REMOTEWRITE_VERSION}/opennms-prometheus-remotewrite-plugin.kar"
)
# As the role does: the file in the deploy volume names its version, so a bump downloads
# the new one, and every other version goes first, so Karaf never sees two. The temporary
# name keeps a broken or tampered download out of Karaf, and the init fails on it.
_REMOTEWRITE_KAR_SCRIPT = f"""deploy=/opt/opennms/deploy
kar="$$deploy/opennms-prometheus-remotewrite-plugin-{_REMOTEWRITE_VERSION}.kar"
for old in "$$deploy"/opennms-prometheus-remotewrite-plugin-*.kar; do
  [ "$$old" = "$$kar" ] || rm -f "$$old"
done
if [ ! -f "$$kar" ]; then
  curl -fsSL --retry 3 -o "$$kar.part" {_REMOTEWRITE_KAR_URL}
  if ! echo "{_REMOTEWRITE_SHA256}  $$kar.part" | sha256sum -c - >/dev/null; then
    rm -f "$$kar.part"
    echo "the remote write plugin download does not match its sha256" >&2
    exit 1
  fi
  mv "$$kar.part" "$$kar"
fi
"""


def _opennms_core(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    db = spec.components[comp.peers["database"][0]]
    derived = derived_vars(spec, alloc, comp, node)
    etc = "/opt/opennms-etc-overlay"
    overlay = {
        f"{etc}/featuresBoot.d/disable-datachoices.boot": "!datachoices\n",
        f"{etc}/opennms.properties.d/usage-data-collection.properties": (
            "opennms.userDataCollection.show=false\n"
        ),
    }
    volumes = {"etc": "/opt/opennms/etc", "data": "/opennms-data"}
    init_script = _SCV_SCRIPT
    init_network = "none"
    broker = derived.get("opennms_properties_message_broker")
    if broker is not None:
        # The Core's IPC over Kafka needs no feature: these properties switch it on.
        overlay[f"{etc}/opennms.properties.d/kafka.properties"] = _properties(broker)
    flows = derived.get("opennms_elastic_flows")
    if flows is not None:
        # The Core reads flows from here, and persists them when no Sentinel does.
        overlay[f"{etc}/org.opennms.features.flows.persistence.elastic.cfg"] = _properties(flows)
    if derived.get("opennms_core_flow_adapters_enabled") is False:
        init_script += _FLOW_ADAPTERS_OFF_SCRIPT
    store = derived.get("opennms_remotewrite")
    if store is not None:
        # The files the opennms_core role writes for the remote_write plugin.
        overlay[f"{etc}/opennms.properties.d/timeseries.properties"] = (
            "org.opennms.timeseries.strategy=integration\n"
        )
        overlay[f"{etc}/featuresBoot.d/tss-prometheus.boot"] = (
            "opennms-plugins-prometheus-remotewrite\n"
        )
        overlay[f"{etc}/org.opennms.plugins.tss.prometheus.cfg"] = _properties(
            {"writeUrl": store["write_url"], "readUrl": store["read_url"], "organizationId": ""}
        )
        volumes["deploy"] = "/opt/opennms/deploy"
        init_script += _REMOTEWRITE_KAR_SCRIPT
        # The engine's default bridge reaches the internet; the lab's networks need not.
        init_network = "bridge"
    jvm = _spec_var(comp, _JVM_CONF)
    # The entrypoint passes JAVA_OPTS to the Core's JVM only. Without a heap var, half the
    # memory limit leaves the rest of the container for metaspace and native memory.
    opts = [f"-Xmx{jvm.get('JAVA_HEAP_SIZE', comp.size.memory_mib // 2)}m"]
    if "JAVA_INITIAL_HEAP_SIZE" in jvm:
        opts.insert(0, f"-Xms{jvm['JAVA_INITIAL_HEAP_SIZE']}m")
    # The image's own JAVA_OPTS sets the metaspace limit. The Base64 option is the
    # opennms_core role's default workaround for CVE-2026-114938. Options from the spec
    # come last, so HotSpot lets them win.
    opts += ["-XX:MaxMetaspaceSize=512m", "-XX:-UseBASE64Intrinsics"]
    env = {}
    if "profiles" in comp.peers:
        # The entrypoint starts the JVM itself, so bin/opennms's PYROSCOPE_AGENT_ENABLED
        # does nothing here. The agent reads the rest from the environment.
        opts.append("-javaagent:/opt/opennms/agent/pyroscope-agent.jar")
        server = peer_address(alloc, comp.peers["profiles"])
        env["PYROSCOPE_APPLICATION_NAME"] = comp.kind.name
        env["PYROSCOPE_SERVER_ADDRESS"] = f"http://{server}:{_PYROSCOPE_PORT}"
    if "ADDITIONAL_MANAGER_OPTIONS" in jvm:
        opts.append(jvm["ADDITIONAL_MANAGER_OPTIONS"])
    return _Container(
        fields={
            "command": ["-s"],
            "environment": {
                # The pristine opennms-datasources.xml reads these; scv.jce holds the rest.
                "POSTGRES_HOST": peer_address(alloc, comp.peers["database"]),
                "POSTGRES_PORT": str(db.kind.ports["postgresql"]),
                "JAVA_OPTS": " ".join(opts),
                # Every JVM reads this, the installer that checks the PostgreSQL version too.
                "JAVA_TOOL_OPTIONS": (
                    f"-Dopennms.postgresql.maxVersion={_major(db.version) + 1}.0"
                ),
                **_jmx_exporter(spec, alloc, node),
                **env,
            },
            "healthcheck": {
                "test": [
                    "CMD",
                    "curl",
                    "-fsS",
                    "-o",
                    "/dev/null",
                    "http://localhost:8980/opennms/login.jsp",
                ],
                "interval": "30s",
                "timeout": "5s",
                "retries": 3,
                # The first start creates the database schema, which takes minutes.
                "start_period": "10m",
                "start_interval": "5s",
            },
        },
        files=overlay,
        volumes=volumes,
        init=_Init(
            script=init_script,
            network_mode=init_network,
            environment={
                "POSTGRES_PASSWORD": _secret("postgres_password"),
                "OPENNMS_DATASOURCE_DB_PASSWORD": _secret("opennms_datasource_db_password"),
            },
        ),
    )


_MINION_CONTROLLER = "opennms_minion_controller"


def _opennms_minion(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    derived = derived_vars(spec, alloc, comp, node)
    # A location from the spec replaces the default, the component name.
    controller = {**derived[_MINION_CONTROLLER], **_spec_var(comp, _MINION_CONTROLLER)}
    # The entrypoint turns these into -Xms and -Xmx. Its default of 2g for both would
    # fill a small container, so the heap is half the memory limit, as on the Core.
    heap = f"{comp.size.memory_mib // 2}m"
    overlay = "/opt/minion-etc-overlay"
    return _Container(
        fields={
            "environment": {
                "JAVA_MIN_MEM": heap,
                "JAVA_MAX_MEM": heap,
                # The opennms_minion role's default workaround for CVE-2026-114938.
                "JAVA_OPTS": "-XX:-UseBASE64Intrinsics",
                # The Minion package on a VM listens for every flow protocol on 9999.
                # The image only does so when asked, and on 50000 by default.
                "FLOWS_LISTENER_ENABLED": "true",
                "FLOWS_PORT": "9999",
                **_jmx_exporter(spec, alloc, node),
            },
            "healthcheck": {
                "test": ["CMD", "/health.sh"],
                "interval": "30s",
                "timeout": "5s",
                "retries": 3,
                "start_period": "5m",
                "start_interval": "5s",
            },
        },
        # The files the opennms_minion role writes for Kafka IPC. The entrypoint copies
        # the overlay into etc last, so these win over its own MINION_* defaults.
        files={
            f"{overlay}/featuresBoot.d/disable-activemq.boot": (
                "!minion-jms\n!opennms-core-ipc-jms\n"
            ),
            f"{overlay}/featuresBoot.d/kafka.boot": "opennms-core-ipc-kafka\n",
            f"{overlay}/org.opennms.core.ipc.kafka.cfg": _properties(
                derived["opennms_minion_kafka"]
            ),
            f"{overlay}/org.opennms.minion.controller.cfg": _properties(controller),
        },
    )


_KAFKA_DATA = "/var/lib/kafka/data"


def _kafka(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    props = {**derived_vars(spec, alloc, comp, node)["kafka_server_properties"]}
    props["log.dirs"] = _KAFKA_DATA
    heap = comp.size.memory_mib // 2
    return _Container(
        fields={
            # The image's default heap of 1g would not fit a container under 2Gi.
            "environment": {"KAFKA_HEAP_OPTS": f"-Xms{heap}m -Xmx{heap}m"},
            "healthcheck": {
                # KRaft opens 9092 before the broker serves requests, so an open port is
                # not enough. The tool's JVM would otherwise take the broker's heap.
                "test": [
                    "CMD-SHELL",
                    (
                        "KAFKA_HEAP_OPTS=-Xmx128m /opt/kafka/bin/kafka-broker-api-versions.sh"
                        " --bootstrap-server localhost:9092 > /dev/null"
                    ),
                ],
                "interval": "5s",
                "timeout": "10s",
                "retries": 30,
            },
        },
        # The image starts from a server.properties mounted here, the same broker config
        # the stub_kafka role writes on a VM.
        files={"/mnt/shared/config/server.properties": _properties(props)},
        volumes={"data": _KAFKA_DATA},
    )


_SENTINEL_CONTROLLER = "opennms_sentinel_controller"
_SENTINEL_ETC = "/opt/sentinel-etc-overlay"

# The flow adapters the opennms_sentinel role configures by default, by file suffix:
# the queue and the adapter class.
_SENTINEL_ADAPTERS = {
    "netflow5": (
        "Netflow-5",
        "org.opennms.netmgt.telemetry.protocols.netflow.adapter.netflow5.Netflow5Adapter",
    ),
    "netflow9": (
        "Netflow-9",
        "org.opennms.netmgt.telemetry.protocols.netflow.adapter.netflow9.Netflow9Adapter",
    ),
    "ipfix": ("IPFIX", "org.opennms.netmgt.telemetry.protocols.netflow.adapter.ipfix.IpfixAdapter"),
    "sflow": ("SFlow", "org.opennms.netmgt.telemetry.protocols.sflow.adapter.SFlowAdapter"),
}


def _opennms_sentinel(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    derived = derived_vars(spec, alloc, comp, node)
    db = spec.components[comp.peers["database"][0]]
    # A location from the spec replaces the default, the component name.
    controller = {**derived[_SENTINEL_CONTROLLER], **_spec_var(comp, _SENTINEL_CONTROLLER)}
    heap = f"{comp.size.memory_mib // 2}m"
    overlay = _SENTINEL_ETC
    kafka = _properties(derived["opennms_sentinel_kafka"])
    # The files the opennms_sentinel role writes. The entrypoint copies the overlay into
    # etc last, so these win over the image's defaults.
    files = {
        f"{overlay}/org.opennms.core.ipc.sink.kafka.cfg": kafka,
        f"{overlay}/org.opennms.core.ipc.sink.kafka.consumer.cfg": kafka,
        f"{overlay}/org.opennms.features.flows.persistence.elastic.cfg": _properties(
            derived["opennms_elastic_flows"]
        ),
        f"{overlay}/org.opennms.sentinel.controller.cfg": _properties(controller),
        # The image's /health.sh asks this REST service, which the image does not boot.
        f"{overlay}/featuresBoot.d/health.boot": "opennms-health-rest-service\n",
    }
    for name, (queue, adapter) in _SENTINEL_ADAPTERS.items():
        files[f"{overlay}/org.opennms.features.telemetry.adapters-{name}.cfg"] = _properties(
            {"name": queue, "adapters.0.name": f"{queue}-Adapter", "adapters.0.class-name": adapter}
        )
    return _Container(
        fields={
            "environment": {
                # The image's datasource config reads these. The password stays in `.env`.
                "POSTGRES_HOST": peer_address(alloc, comp.peers["database"]),
                "POSTGRES_PORT": str(db.kind.ports["postgresql"]),
                "POSTGRES_USER": "opennms",
                "POSTGRES_PASSWORD": _secret("opennms_datasource_db_password"),
                "POSTGRES_DB": "opennms",
                # The entrypoint boots the Kafka IPC and flow features from these.
                "SENTINEL_IPC": "kafka",
                "SENTINEL_FLOWS_ENABLED": "true",
                # Half the memory limit, as on the Minion.
                "JAVA_MIN_MEM": heap,
                "JAVA_MAX_MEM": heap,
                # The opennms_sentinel role's default workaround for CVE-2026-114938.
                "JAVA_OPTS": "-XX:-UseBASE64Intrinsics",
                **_jmx_exporter(spec, alloc, node),
            },
            "healthcheck": {
                "test": ["CMD", "/health.sh"],
                "interval": "30s",
                "timeout": "5s",
                "retries": 3,
                "start_period": "5m",
                "start_interval": "5s",
            },
        },
        files=files,
    )


def _elasticsearch(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    heap = comp.size.memory_mib // 2
    return _Container(
        fields={
            "environment": {
                # A single node skips the bootstrap checks, vm.max_map_count among them.
                "discovery.type": "single-node",
                "xpack.security.enabled": "false",
                "ES_JAVA_OPTS": f"-Xms{heap}m -Xmx{heap}m",
            },
            "healthcheck": {
                "test": [
                    "CMD",
                    "curl",
                    "-fsS",
                    "-o",
                    "/dev/null",
                    "http://localhost:9200/_cluster/health?wait_for_status=yellow&timeout=1s",
                ],
                "interval": "5s",
                "timeout": "5s",
                "retries": 60,
            },
        },
        volumes={"data": "/usr/share/elasticsearch/data"},
    )


def _victoriametrics(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    return _Container(
        fields={
            # The retention the stub_victoriametrics role sets.
            "command": ["-storageDataPath=/storage", "-retentionPeriod=1d"],
            "healthcheck": {
                "test": ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8428/health"],
                "interval": "2s",
                "timeout": "2s",
                "retries": 30,
            },
        },
        volumes={"data": "/storage"},
    )


_MIMIR_CONFIG = "/etc/mimir/mimir.yaml"


def _mimir(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    # Mimir finds no address of its own on a network outside the private ranges, so every
    # ring names one: the address the Core reaches it on, else its first network's.
    addr = derived_vars(spec, alloc, comp, node).get(
        "mimir_instance_addr", str(node.internal[comp.networks[0]])
    )

    def ring(**extra: int) -> dict[str, Any]:
        # A new mapping for each use, so the YAML has no anchors and aliases.
        return {"instance_addr": addr, "kvstore": {"store": "inmemory"}, **extra}

    data = "/data"
    # The single-node config the stub_mimir role renders, with its OpenNMS limits.
    config = {
        "multitenancy_enabled": False,
        "server": {"http_listen_port": comp.kind.ports["http"], "log_level": "warn"},
        "limits": {
            "ingestion_rate": 1000000,
            "ingestion_burst_size": 2000000,
            "max_global_series_per_user": 0,
            "max_global_series_per_metric": 0,
        },
        "ingester": {"ring": ring(replication_factor=1)},
        "distributor": {"ring": ring()},
        "ruler": {"rule_path": f"{data}/data-ruler", "ring": ring()},
        "alertmanager": {"data_dir": f"{data}/data-alertmanager", "sharding_ring": ring()},
        "memberlist": {"advertise_addr": addr},
        "store_gateway": {"sharding_ring": ring(replication_factor=1)},
        "compactor": {"data_dir": f"{data}/compactor", "sharding_ring": ring()},
        "frontend": {"address": addr},
        "blocks_storage": {
            "backend": "filesystem",
            "filesystem": {"dir": f"{data}/blocks"},
            "tsdb": {"dir": f"{data}/tsdb"},
            "bucket_store": {"sync_dir": f"{data}/tsdb-sync"},
        },
        "ruler_storage": {"backend": "filesystem", "filesystem": {"dir": f"{data}/ruler"}},
        "alertmanager_storage": {
            "backend": "filesystem",
            "filesystem": {"dir": f"{data}/alertmanager"},
        },
    }
    # The image has no shell, so no healthcheck: the Core waits for it to start.
    return _Container(
        fields={"command": [f"-config.file={_MIMIR_CONFIG}"]},
        files={_MIMIR_CONFIG: yaml.safe_dump(config, sort_keys=False)},
        volumes={"data": data},
    )


def _nl6(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    return _Container(
        fields={
            # nl6 creates a tun device and veth pairs and routes the simulated devices.
            # SYS_ADMIN: its device netns needs `mount --make-shared /var/run/netns`.
            "cap_add": ["NET_ADMIN", "SYS_ADMIN"],
            # Docker's default AppArmor profile denies that mount.
            "security_opt": ["apparmor=unconfined"],
            "devices": ["/dev/net/tun"],
            # nl6 cannot set it itself: /proc/sys is read-only in a container.
            "sysctls": {"net.ipv4.ip_forward": 1},
            "healthcheck": {
                "test": ["CMD", "wget", "-q", "-O", "-", "http://localhost:8080/api/v1/status"],
                "interval": "2s",
                "timeout": "2s",
                "retries": 30,
            },
        }
    )


# The file of the 37.0.0 image without its comments, but listening on every address: the
# image's shell answers inside the container only. The overlay replaces the whole file.
_SENTINEL_SHELL = """sshPort = 8301
sshHost = 0.0.0.0
sshIdleTimeout = 1800000
sshRealm = karaf
sshRole = ssh
sftpEnabled = false
hostKey = $${karaf.etc}/host.key
completionMode = GLOBAL
disableLogout = false
disableEofExit = false
"""


def _open_sentinel_shell(part: _Container) -> _Container:
    shell = {f"{_SENTINEL_ETC}/org.apache.karaf.shell.cfg": _SENTINEL_SHELL}
    return replace(part, files={**part.files, **shell})


def _keep_30_days(part: _Container) -> _Container:
    flag = "-retentionPeriod="
    command = [f"{flag}30d" if a.startswith(flag) else a for a in part.fields["command"]]
    return replace(part, fields={**part.fields, "command": command})


def _reach(viewer: Node, target: Node) -> str | None:
    """The address `viewer` reaches `target` at, on the first network they share, or None."""
    net = next((n for n in viewer.internal if n in target.internal), None)
    return None if net is None else str(target.internal[net])


def _kind_nodes(spec: Spec, alloc: Allocation, *kinds: str) -> list[Node]:
    return [n for n in alloc.nodes if spec.components[n.component].kind.name in kinds]


# The `app` label Prometheus gives the JMX metrics of each OpenNMS kind, as on a VM.
_JMX_APPS = {"opennms-core": "core", "opennms-minion": "minion", "opennms-sentinel": "sentinel"}
_PYROSCOPE_PORT = 4040


def _jmx_exporter(spec: Spec, alloc: Allocation, node: Node) -> dict[str, str]:
    """The environment that has an OpenNMS image's entrypoint start the JMX exporter.

    It answers on JMX_PORT, and only when a prometheus reaches the node.
    """
    if not any(_reach(p, node) for p in _kind_nodes(spec, alloc, "prometheus")):
        return {}
    return {"PROM_JMX_EXPORTER_ENABLED": "true", "PROM_JMX_EXPORTER_PORT": str(JMX_PORT)}


def _wget(url: str) -> dict[str, Any]:
    """A healthcheck that asks `url` inside the container, for images that carry wget."""
    return {
        "test": ["CMD", "wget", "-q", "-O", "/dev/null", url],
        "interval": "10s",
        "timeout": "5s",
        "retries": 3,
        "start_period": "2m",
        "start_interval": "2s",
    }


def _peer_url(spec: Spec, alloc: Allocation, comp: Component, role: str, port: str) -> str:
    """http://address:port of the component's peer for `role`, its first node.

    The recipe's ports win, as in the endpoints: the Core serves plain HTTP on 8980 here.
    """
    kind = spec.components[comp.peers[role][0]].kind
    number = {**kind.ports, **_RECIPES[kind.name].ports}[port]
    return f"http://{peer_address(alloc, comp.peers[role])}:{number}"


def _grafana(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    peers = comp.peers
    sources: list[dict[str, Any]] = []
    env = {"GF_SECURITY_ADMIN_PASSWORD": _secret("grafana_admin_password")}
    files = {}
    if "core" in peers:
        sources += opennms_datasources(f"{_peer_url(spec, alloc, comp, 'core', 'web')}/opennms")
        # The OpenNMS app ships the OpenNMS datasources. Grafana downloads it on the first
        # start, and the app must be switched on.
        env["GF_INSTALL_PLUGINS"] = "opennms-opennms-app"
        files["/etc/grafana/provisioning/plugins/opennms.yml"] = yaml.safe_dump(
            {
                "apiVersion": 1,
                "apps": [{"type": "opennms-opennms-app", "org_id": 1, "disabled": False}],
            }
        )
    if "prometheus" in peers:
        sources.append(prometheus_datasource(_peer_url(spec, alloc, comp, "prometheus", "web")))
    if "profiles" in peers:
        sources.append(pyroscope_datasource(_peer_url(spec, alloc, comp, "profiles", "web")))
    if "timeseries" in peers:
        store = spec.components[peers["timeseries"][0]]
        url = f"{_peer_url(spec, alloc, comp, 'timeseries', 'http')}/prometheus"
        sources.append(store_datasource(store.kind.name, url))
    files["/etc/grafana/provisioning/datasources/olab.yml"] = yaml.safe_dump(
        {"apiVersion": 1, "datasources": sources}, sort_keys=False
    )
    return _Container(
        fields={"environment": env, "healthcheck": _wget("http://localhost:3000/api/health")},
        files=files,
        volumes={"data": "/var/lib/grafana"},
    )


def _prometheus(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    def job(name: str, kinds: tuple[str, ...], port: int, **labels: str) -> dict[str, Any]:
        static = [
            {"targets": [f"{addr}:{port}"], "labels": {"instance": n.hostname, **labels}}
            for n in _kind_nodes(spec, alloc, *kinds)
            if (addr := _reach(node, n))
        ]
        return {"job_name": name, "static_configs": static}

    jobs = [
        {
            "job_name": "prometheus",
            "static_configs": [
                {"targets": ["localhost:9090"], "labels": {"instance": node.hostname}}
            ],
        },
        *(job("jmx", (kind,), JMX_PORT, app=app) for kind, app in _JMX_APPS.items()),
        job("victoriametrics", ("victoriametrics",), 8428),
        job("mimir", ("mimir",), 8080),
        job("pyroscope", ("pyroscope",), _PYROSCOPE_PORT),
        job("grafana", ("grafana",), 3000),
    ]
    # One jmx job holds the targets of every OpenNMS kind, as on a VM.
    jmx = [c for j in jobs if j["job_name"] == "jmx" for c in j["static_configs"]]
    jobs = [j for j in jobs if j["job_name"] != "jmx" and j["static_configs"]]
    if jmx:
        jobs.insert(1, {"job_name": "jmx", "static_configs": jmx})
    config = {"global": {"scrape_interval": "15s"}, "scrape_configs": jobs}
    return _Container(
        fields={"healthcheck": _wget("http://localhost:9090/-/ready")},
        files={"/etc/prometheus/prometheus.yml": yaml.safe_dump(config, sort_keys=False)},
        volumes={"data": "/prometheus"},
    )


def _pyroscope(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    # The image has no shell and no wget, so the service has no healthcheck.
    return _Container(
        fields={
            # Arguments replace the image's CMD, so the bundled config file is named again.
            "command": ["-config.file=/etc/pyroscope/config.yaml", "-usage-stats.enabled=false"],
        },
        volumes={
            "data": "/data",
            "compactor": "/data-compactor",
            "metastore": "/data-metastore",
        },
    )


def _kafbat(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    broker = spec.components[comp.peers["broker"][0]]
    address = peer_address(alloc, comp.peers["broker"])
    port = comp.kind.ports["web"]
    return _Container(
        fields={
            "environment": {
                "KAFKA_CLUSTERS_0_NAME": spec.name,
                "KAFKA_CLUSTERS_0_BOOTSTRAPSERVERS": f"{address}:{broker.kind.ports['broker']}",
                # Not the image's 8080, which nl6 takes in a bundle.
                "SERVER_PORT": str(port),
            },
            "healthcheck": _wget(f"http://localhost:{port}/actuator/health"),
        }
    )


_PGADMIN_DIR = "/etc/olab-pgadmin"


def _pgadmin(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> _Container:
    db = spec.components[comp.peers["database"][0]]
    port = comp.kind.ports["web"]
    # pgAdmin reads the file on its first start, as on the monitoring VM.
    servers = {
        "Servers": {
            "1": {
                "Name": spec.name,
                "Group": "Servers",
                "Host": peer_address(alloc, comp.peers["database"]),
                "Port": db.kind.ports["postgresql"],
                "MaintenanceDB": "postgres",
                "Username": "postgres",
                "SSLMode": "prefer",
            }
        }
    }
    return _Container(
        fields={
            "environment": {
                "PGADMIN_DEFAULT_EMAIL": PGADMIN_EMAIL,
                "PGADMIN_DEFAULT_PASSWORD": _secret("pgadmin_admin_password"),
                "PGADMIN_LISTEN_PORT": str(port),
                "PGADMIN_SERVER_JSON_FILE": f"{_PGADMIN_DIR}/servers.json",
            },
            "healthcheck": _wget(f"http://localhost:{port}/misc/ping"),
        },
        files={f"{_PGADMIN_DIR}/servers.json": json.dumps(servers, indent=2) + "\n"},
        volumes={"data": "/var/lib/pgadmin"},
    )


_RECIPES: dict[str, _Recipe] = {
    "postgresql": _Recipe(image="postgres:{version}", container=_postgresql),
    "opennms-core": _Recipe(
        image="opennms/horizon:{version}",
        container=_opennms_core,
        # Plain HTTP: the VM Core's HTTPS on 8443 comes from the Ansible role.
        ports={"web": 8980},
        waits_for=("database", "broker", "flows", "timeseries"),
        vars={
            _JVM_CONF: frozenset(
                {"JAVA_HEAP_SIZE", "JAVA_INITIAL_HEAP_SIZE", "ADDITIONAL_MANAGER_OPTIONS"}
            )
        },
        bundle_ports={"web UI": 8980, "Karaf shell": 8101},
        config_dir=("/opt/opennms-etc-overlay", "etc"),
    ),
    "opennms-minion": _Recipe(
        image="opennms/minion:{version}",
        container=_opennms_minion,
        waits_for=("broker",),
        # As on a VM, where site.yml installs the Minions after the Core.
        starts_after=("opennms-core",),
        vars={_MINION_CONTROLLER: frozenset({"location"})},
        bundle_ports={"Karaf shell": 8201},
        config_dir=("/opt/minion-etc-overlay", "etc"),
    ),
    "opennms-sentinel": _Recipe(
        image="opennms/sentinel:{version}",
        container=_opennms_sentinel,
        waits_for=("database", "broker", "flows"),
        # As on a VM, where site.yml installs the Sentinels after the Core, which creates
        # the database schema.
        starts_after=("opennms-core",),
        vars={_SENTINEL_CONTROLLER: frozenset({"location"})},
        bundle_ports={"Karaf shell": 8301},
        config_dir=(_SENTINEL_ETC, "etc"),
        bundle=_open_sentinel_shell,
    ),
    "kafka": _Recipe(
        image="apache/kafka:{version}",
        container=_kafka,
        config_dir=("/mnt/shared/config", ""),
    ),
    "elasticsearch": _Recipe(
        image="docker.elastic.co/elasticsearch/elasticsearch:{version}",
        container=_elasticsearch,
        ports={"http": 9200},
        bundle_ports={"API": 9200},
    ),
    # The release tags carry a v, the spec's version does not.
    "victoriametrics": _Recipe(
        image="victoriametrics/victoria-metrics:v{version}",
        container=_victoriametrics,
        ports={"http": 8428},
        bundle=_keep_30_days,
    ),
    "mimir": _Recipe(
        image="grafana/mimir:{version}",
        container=_mimir,
        ports={"http": 8080},
        config_dir=("/etc/mimir", ""),
    ),
    # The release tags carry a v, the spec's version does not.
    "nl6": _Recipe(
        image="ghcr.io/labmonkeys-space/nl6:v{version}",
        container=_nl6,
        ports={"api": 8080},
        bundle_ports={"API": 8080},
    ),
    # The apps of the monitoring VM, with the images its role pins.
    "grafana": _Recipe(
        image="docker.io/grafana/grafana:{version}",
        container=_grafana,
        ports={"web": 3000},
        bundle_ports={"web UI": 3000},
        config_dir=("/etc/grafana/provisioning", "provisioning"),
    ),
    # The release tags carry a v, the spec's version does not.
    "prometheus": _Recipe(
        image="quay.io/prometheus/prometheus:v{version}",
        container=_prometheus,
        ports={"web": 9090},
        bundle_ports={"web UI": 9090},
        config_dir=("/etc/prometheus", ""),
    ),
    "pyroscope": _Recipe(
        image="docker.io/grafana/pyroscope:{version}",
        container=_pyroscope,
        ports={"web": _PYROSCOPE_PORT},
        bundle_ports={"web UI": _PYROSCOPE_PORT},
    ),
    "kafbat": _Recipe(
        image="ghcr.io/kafbat/kafka-ui:v{version}",
        container=_kafbat,
        ports={"web": 8081},
        waits_for=("broker",),
        bundle_ports={"web UI": 8081},
    ),
    "pgadmin": _Recipe(
        image="docker.io/dpage/pgadmin4:{version}",
        container=_pgadmin,
        ports={"web": 5050},
        waits_for=("database",),
        bundle_ports={"web UI": 5050},
        config_dir=(_PGADMIN_DIR, ""),
    ),
}


def _major(version: str) -> int | None:
    """The leading integer of an image tag, 18 for "18", "18.1" and "18-alpine"."""
    match = re.match(r"\d+", version)
    return int(match.group()) if match else None


_HELPER_SUFFIX = re.compile(r"-(init|route(-\d+)?)$")
# Docker's tag grammar. It also keeps a $ out of the image line, where Compose would
# interpolate it.
_IMAGE_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


def cpu_probe_image(spec: Spec) -> str:
    """The image that shows whether the engine's CPU can run the lab, or "" for none.

    The OpenNMS images are the ones with a CPU floor (x86-64-v3 since UBI 10), and Core,
    Minion and Sentinel share a base, so the first OpenNMS component in spec order stands
    for all of them.
    """
    for comp in spec.components.values():
        if comp.kind.name.startswith("opennms-"):
            return _RECIPES[comp.kind.name].image.format(version=comp.version)
    return ""


def check_spec(spec: Spec) -> None:
    """Raise SpecError, naming the field, for the first feature the compose provider cannot run."""
    gateway = gateway_component(spec)
    if gateway is not None:
        raise SpecError(
            f"components.{gateway.name}.kind",
            "a gateway has no meaning on the compose provider, remove it or use a VM provider",
        )
    if spec.measurement:
        raise SpecError(
            "measurement", "the compose provider cannot hold a lab still for a measurement"
        )
    if spec.external:
        raise SpecError(
            f"external.{next(iter(spec.external))}",
            "the compose provider runs no Ansible, so it cannot configure external hosts",
        )
    if spec.post_deploy:
        raise SpecError(
            "post_deploy[0]", "the compose provider runs no Ansible, so it cannot run playbooks"
        )
    check_provider(spec, "compose")
    for comp in spec.components.values():
        base = f"components.{comp.name}"
        recipe = _RECIPES[comp.kind.name]
        # The helper services of node k are k-init and k-route, k-route-2, ... Node keys
        # are the component name or name-NN, so this keeps every service name unique.
        if _HELPER_SUFFIX.search(comp.name):
            raise SpecError(
                base, "names ending in -init or -route[-n] belong to helper services, rename it"
            )
        if not comp.networks:
            raise SpecError(
                f"{base}.networks", "a container gets its address on a network, list at least one"
            )
        if not _IMAGE_TAG.fullmatch(comp.version):
            raise SpecError(
                f"{base}.version",
                f"{comp.version!r} is not an image tag, use letters, digits, _, . and -",
            )
        # The Core bounds the PostgreSQL version it accepts by the database's major.
        if comp.kind.name == "postgresql":
            major = _major(comp.version)
            if major is None:
                raise SpecError(
                    f"{base}.version",
                    f"{comp.version!r} has no major version, use a tag such as 18 or 18-alpine",
                )
            # The data volume sits at /var/lib/postgresql, the layout of the 18 images.
            # Older images keep their data in an anonymous volume under it, which
            # `olab down` would lose track of.
            if major < 18:
                raise SpecError(
                    f"{base}.version",
                    f"PostgreSQL {major} is not supported on the compose provider, use 18 or newer",
                )
        for name, value in comp.vars.items():
            where = f"{base}.vars.{name}"
            if name not in recipe.vars:
                accepted = sorted(recipe.vars) or "no vars"
                raise SpecError(
                    where,
                    f"is not translated on the compose provider, {comp.name} takes {accepted}",
                )
            if not isinstance(value, dict):
                raise SpecError(where, "must be a mapping")
            for key, item in value.items():
                if key not in recipe.vars[name]:
                    raise SpecError(
                        f"{where}.{key}",
                        f"is not translated on the compose provider, "
                        f"{name} takes {sorted(recipe.vars[name])}",
                    )
                # Each value becomes one line of a properties file or one option.
                if not isinstance(item, (str, int)) or re.search(r"[\r\n]", str(item)):
                    raise SpecError(f"{where}.{key}", "must be a string or a number on one line")
                # The heap becomes -Xmx<value>m, so anything but MiB fails the JVM late.
                # ASCII digits only: str.isdigit() also takes "²", which int() refuses.
                if key in _HEAP_KEYS and (not re.fullmatch(r"[0-9]+", str(item)) or int(item) == 0):
                    raise SpecError(
                        f"{where}.{key}", "must be a positive integer of MiB, such as 2048"
                    )
    # published() numbers the lab's ports from the start of its block, one per node and
    # port. The refusal names the component that publishes the most, the one to shrink.
    ports = {c.name: c.count * len(_RECIPES[c.kind.name].ports) for c in spec.components.values()}
    if sum(ports.values()) > PORT_BLOCK_SIZE:
        raise SpecError(
            f"components.{max(ports, key=ports.__getitem__)}.count",
            f"the compose provider publishes at most {PORT_BLOCK_SIZE} ports per lab, "
            f"this lab needs {sum(ports.values())}",
        )


def _nodes(alloc: Allocation, comp: str) -> list[Node]:
    return [n for n in alloc.nodes if n.component == comp]


def published(spec: Spec, alloc: Allocation) -> dict[str, dict[str, int]]:
    """The host port of each published container port, by node key and port name.

    The node key is the component name when its count is 1. Ports are numbered from
    `alloc.port_base` in spec order of component, node and port name, so they stay
    stable while the spec keeps its components. `check_spec` keeps them in the lab's block.
    """
    out: dict[str, dict[str, int]] = {}
    assert alloc.port_base is not None, "published() needs a compose allocation"
    port = alloc.port_base
    for comp in spec.components.values():
        names = _RECIPES[comp.kind.name].ports
        for node in _nodes(alloc, comp.name):
            for name in names:
                out.setdefault(node.key, {})[name] = port
                port += 1
    return out


def _route_helpers(node: Node, hops: list[tuple[str, str]]) -> dict[str, dict[str, Any]]:
    """Services that add the node's routes inside its network namespace and stay up.

    The OpenNMS images have no `ip` binary and run unprivileged, so a busybox helper
    shares the namespace. `replace` keeps a rerun idempotent. `restart: true` reruns the
    helper when Compose restarts the node, whose new namespace has lost the route.
    The helper stays up because `up --wait` fails on a service that exits, even with 0,
    unless another service waits for its completion. Its health is the route, so
    `--wait` and `docker compose ps` never show a lab healthy without it.
    """
    out = {}
    for i, (to, via) in enumerate(hops):
        name = f"{node.key}-route" if i == 0 else f"{node.key}-route-{i + 1}"
        out[name] = {
            # Pinned by digest, as it runs with NET_ADMIN; Renovate moves tag and digest.
            "image": "busybox:1.38@sha256:850f8d5ddea5167d5818f023fbbf809d9dcffc9d3c844e597e26b27b401ab7d5",  # noqa: E501
            "network_mode": f"service:{node.key}",
            "cap_add": ["NET_ADMIN"],
            "depends_on": {node.key: {"condition": "service_started", "restart": True}},
            "command": ["sh", "-c", f"ip route replace {to} via {via} && exec sleep infinity"],
            "healthcheck": {
                # The space after the address keeps .1 from matching .10.
                "test": ["CMD-SHELL", f"ip route show {to} | grep -q 'via {via} '"],
                "interval": "30s",
                "start_period": "30s",
                "start_interval": "1s",
            },
            # sleep as PID 1 ignores SIGTERM, and there is nothing to shut down cleanly.
            "stop_signal": "SIGKILL",
            "restart": "no",
        }
    return out


# How one node's volumes, files and init script appear in the project: the keys they add
# to its service, and the keys of its init service, None without an init.
_Placement = Callable[[Node, _Container], tuple[dict[str, Any], dict[str, Any] | None]]


def _document(
    spec: Spec,
    alloc: Allocation,
    name: str,
    parts: dict[str, _Container],
    place: _Placement,
    ports: dict[str, list[str]],
) -> dict[str, Any]:
    """The Compose document named `name` with the containers `parts`, by node key.

    Each node gets one service with the allocation's fixed addresses, its limits, and the
    order its recipe asks for. `ports` holds the `ports` of each service that has some.
    """
    services: dict[str, dict[str, Any]] = {}
    volumes: dict[str, dict] = {}
    hops = routes(spec, alloc)
    for node in alloc.nodes:
        comp = spec.components[node.component]
        recipe = _RECIPES[comp.kind.name]
        part = parts[node.key]
        image = recipe.image.format(version=comp.version)
        volumes.update((_volume(node, name), {}) for name in part.volumes)
        # The components whose services must be up before this node starts: healthy, or
        # started for an image that has no way to check its health.
        before = [comp.peers[role][0] for role in recipe.waits_for if role in comp.peers]
        before += [c.name for c in spec.components.values() if c.kind.name in recipe.starts_after]
        depends_on = {
            peer.key: {
                "condition": "service_healthy"
                if "healthcheck" in parts[peer.key].fields
                else "service_started"
            }
            for name in before
            for peer in _nodes(alloc, name)
        }
        placed, init = place(node, part)
        if init is not None:
            services[f"{node.key}-init"] = {"image": image, **init}
            depends_on[f"{node.key}-init"] = {"condition": "service_completed_successfully"}
        service: dict[str, Any] = {
            "image": image,
            "networks": {net: {"ipv4_address": str(a)} for net, a in node.internal.items()},
            # From the spec, not the allocation: a re-up keeps the allocation, and the
            # limits must match the heap the recipe derives from the same size.
            "deploy": {
                "resources": {
                    "limits": {"cpus": str(comp.size.vcpu), "memory": f"{comp.size.memory_mib}M"}
                }
            },
            **part.fields,
            **placed,
        }
        if depends_on:
            service["depends_on"] = depends_on
        if node.key in ports:
            service["ports"] = ports[node.key]
        services[node.key] = service
        services.update(_route_helpers(node, hops[node.hostname]))
    doc: dict[str, Any] = {
        "name": name,
        "services": services,
        "networks": {
            net: {"ipam": {"config": [{"subnet": str(n.cidr)}]}}
            for net, n in alloc.networks.items()
        },
    }
    if volumes:
        doc["volumes"] = volumes
    return doc


def _volume(node: Node, name: str) -> str:
    """The project's name for the volume `name` of a node."""
    return f"{node.key}-{name}"


def _parts(spec: Spec, alloc: Allocation) -> dict[str, _Container]:
    """What the recipe of each node adds to its service, by node key."""
    return {
        node.key: _RECIPES[comp.kind.name].container(spec, alloc, comp, node)
        for node in alloc.nodes
        for comp in [spec.components[node.component]]
    }


def render_project(
    spec: Spec, alloc: Allocation, secrets: dict[str, str]
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return the Compose document for a spec that passed `check_spec`, and its `.env`.

    The document names the project `olab-<deployment>`, gives each node one service with
    the allocation's fixed addresses, and publishes ports on 127.0.0.1 only. It refers to
    each secret as `${KEY}`, the key upper-cased; the `.env` mapping holds the values.
    """
    configs: dict[str, dict[str, str]] = {}

    def inline(node: Node, part: _Container) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Everything in the one document: olab has no path that the engine could mount."""
        mounts = [
            {"type": "volume", "source": _volume(node, name), "target": target}
            for name, target in part.volumes.items()
        ]
        keys: dict[str, Any] = {"volumes": mounts} if mounts else {}
        if part.files:
            keys["configs"] = []
        for target, content in part.files.items():
            # The whole path, so two files with one basename keep their own config.
            name = node.key + target.replace("/", "_")
            configs[name] = {"content": content}
            # The Core's entrypoint copies the overlay into etc keeping the mode, and
            # its installer refuses an etc file it cannot write. Compose mounts 0444 by
            # default. A string keeps the octal mode readable in compose.yml.
            keys["configs"].append({"source": name, "target": target, "mode": "0644"})
        if part.init is None:
            return keys, None
        return keys, {
            "network_mode": part.init.network_mode,
            "entrypoint": ["/bin/bash", "-c"],
            "command": [part.init.script],
            "environment": part.init.environment,
            "volumes": mounts,
        }

    host = published(spec, alloc)
    ports = {
        node.key: [
            f"127.0.0.1:{host[node.key][name]}:{container}"
            for name, container in _RECIPES[spec.components[node.component].kind.name].ports.items()
        ]
        for node in alloc.nodes
        if node.key in host
    }
    doc = _document(spec, alloc, f"olab-{spec.name}", _parts(spec, alloc), inline, ports)
    if configs:
        doc["configs"] = configs
    return doc, {key.upper(): value for key, value in secrets.items()}


def bundle_ports(kind: str) -> dict[str, int]:
    """The ports a bundle publishes for a component of `kind`, by what answers there.

    Each is the same on the host and in the container. {} for a kind it keeps internal.
    """
    recipe = _RECIPES.get(kind)
    return {} if recipe is None else recipe.bundle_ports


def render_bundle(spec: Spec, alloc: Allocation, secrets: dict[str, str]) -> dict[str, str]:
    """The files of a directory that runs the spec with plain Docker Compose, by path.

    For someone who runs the stack without olab: the config is in files they can edit,
    mounted from `<node>/`, and the ports are the standard ones, on 127.0.0.1. `.env`
    holds the secrets, and no other file does. The project has the name of the spec.
    Takes a spec that passed `check_spec` and an allocation from `allocate_bundle`.
    """
    files: dict[str, str] = {}

    def recipe(node: Node) -> _Recipe:
        return _RECIPES[spec.components[node.component].kind.name]

    def mounted(node: Node, part: _Container) -> tuple[dict[str, Any], dict[str, Any] | None]:
        container_dir, sub = recipe(node).config_dir
        host_dir = f"{node.key}/{sub}".rstrip("/")
        for target, content in part.files.items():
            files[host_dir + target.removeprefix(container_dir)] = _literal(content)
        volumes = [f"{_volume(node, name)}:{target}" for name, target in part.volumes.items()]
        # z lets the containers read the files on a host with SELinux.
        config = [f"./{host_dir}:{container_dir}:ro,z"] if part.files else []
        keys = {"volumes": [*volumes, *config]} if volumes or config else {}
        if part.init is None:
            return keys, None
        script = f"{node.key}/init.sh"
        files[script] = _literal(part.init.script)
        return keys, {
            "network_mode": part.init.network_mode,
            "entrypoint": ["/bin/bash", "/init.sh"],
            "environment": part.init.environment,
            "volumes": [*volumes, f"./{script}:/init.sh:ro,z"],
        }

    parts = _parts(spec, alloc)
    parts = {node.key: recipe(node).bundle(parts[node.key]) for node in alloc.nodes}
    ports = {
        node.key: [f"127.0.0.1:{port}:{port}" for port in recipe(node).bundle_ports.values()]
        for node in alloc.nodes
        if recipe(node).bundle_ports
    }
    doc = _document(spec, alloc, spec.name, parts, mounted, ports)
    # Wide enough that no option list is folded over two lines.
    compose = yaml.safe_dump(doc, sort_keys=False, width=1000)
    env = {key.upper(): value for key, value in secrets.items()}
    return {"compose.yml": compose, ".env": _dotenv(env), **files}


def _literal(content: str) -> str:
    """Recipe content as a file of its own, where Compose does not turn `$$` into `$`."""
    return content.replace("$$", "$")


def _dotenv(env: dict[str, str]) -> str:
    # Single quotes keep the values literal: Compose interpolates `$` in unquoted and
    # double-quoted ones.
    return "".join(f"{k}='{v}'\n" for k, v in env.items())


# Where each kind's web app answers behind its published port, by the app's endpoint name.
_URLS = {
    "opennms-core": ("opennms", "web", "/opennms/"),
    "nl6": ("nl6", "api", "/"),
    "elasticsearch": ("elasticsearch", "http", "/"),
    "victoriametrics": ("victoriametrics", "http", "/vmui/"),
    "mimir": ("mimir", "http", "/"),
    "grafana": ("grafana", "web", "/"),
    "prometheus": ("prometheus", "web", "/"),
    "pyroscope": ("pyroscope", "web", "/"),
    "kafbat": ("kafka", "web", "/"),
    "pgadmin": ("pgadmin", "web", "/"),
}
# The login name of the apps that have one. The passwords are in the secrets file.
_LOGINS = {"grafana": GRAFANA_USER, "pgadmin": PGADMIN_EMAIL}


def endpoints(spec: Spec, alloc: Allocation) -> dict[str, Any]:
    """The endpoints file of a compose lab, in the shape `build_endpoints` gives VM labs.

    Hosts have their container addresses and no mgmt address. A component's `ports` are
    the container ports on its networks. Each kind in _URLS has a URL on 127.0.0.1, at
    the host port `published` gives, and an app with a login names it in `logins`.
    """
    ports = published(spec, alloc)
    components: dict[str, Any] = {}
    for name, comp in spec.components.items():
        nodes = _nodes(alloc, name)
        entry: dict[str, Any] = {
            "kind": comp.kind.name,
            "version": comp.version,
            "hosts": [
                {"name": n.hostname, "networks": {k: str(v) for k, v in n.internal.items()}}
                for n in nodes
            ],
            # The recipe's ports win: the Core serves plain HTTP on 8980 in a container.
            "ports": {**comp.kind.ports, **_RECIPES[comp.kind.name].ports},
        }
        cidr = routed_cidr(comp)
        if cidr is not None:
            entry["sim_network"] = cidr
        if comp.kind.name in _URLS:
            app, port, path = _URLS[comp.kind.name]
            entry["urls"] = {app: f"http://127.0.0.1:{ports[nodes[0].key][port]}{path}"}
        if comp.kind.name in _LOGINS:
            entry["logins"] = {_URLS[comp.kind.name][0]: _LOGINS[comp.kind.name]}
        components[name] = entry
    # check_spec refuses measurement labs, external hosts and gateways, so the lab has
    # no measurement mark, no external hosts and no jump host.
    return envelope(spec, alloc, components)


def secret_keys(spec: Spec) -> tuple[str, ...]:
    """The keys of the passwords the lab's services read: the database's, and the admin
    password of each app that has a login."""
    kinds = {c.kind.name for c in spec.components.values()}
    return KEYS + tuple(f"{kind}_admin_password" for kind in _LOGINS if kind in kinds)


def _compose(project: Path, *args: str) -> list[str]:
    return ["docker", "compose", "--project-directory", str(project), *args]


def _project(d: Path) -> Path:
    """The Compose project directory of the deployment directory `d`."""
    return d / "compose"


# The project file, relative to the deployment directory.
PROJECT_FILE = "compose/compose.yml"


def has_project(d: Path) -> bool:
    """Whether `deploy` wrote a Compose project into the deployment directory `d`.

    This marks a compose lab even when its allocation is unreadable.
    """
    return (d / PROJECT_FILE).is_file()


def node_sizes(d: Path) -> dict[str, dict[str, int]] | None:
    """The vCPUs and MiB of each node of the compose lab in `d`, from its rendered project.

    Keys are node keys, values hold `vcpu` and `memory_mib`, as in the VM tfvars.
    None when the project is missing or unreadable.
    """
    try:
        services = yaml.safe_load((d / PROJECT_FILE).read_text())["services"]
        return {
            name: {
                "vcpu": int(limits["cpus"]),
                "memory_mib": int(limits["memory"].removesuffix("M")),
            }
            for name, svc in services.items()
            if (limits := (svc.get("deploy") or {}).get("resources", {}).get("limits"))
        }
    except (OSError, yaml.YAMLError, TypeError, KeyError, ValueError, AttributeError):
        return None


def deploy(
    runner: Runner, spec: Spec, alloc: Allocation, d: Path, env: dict[str, str]
) -> dict[str, Any]:
    """Bring the lab up as a Compose project in `d/compose` and return its endpoints.

    Creates the deployment's secrets when they are missing. Writes `compose.yml`, and
    `.env` with the secrets and mode 0600. Then runs `docker compose up --wait`, which
    returns once every service is healthy and every route to nl6 is set. Raises RunError
    when Compose fails; the project stays for `destroy`. `env` is the environment the
    docker CLI runs in.
    """
    project = _project(d)
    write_project(spec, alloc, ensure_secrets(d, secret_keys(spec)), project)
    runner.run(_compose(project, "up", "-d", "--wait", "--remove-orphans"), env=env)
    return endpoints(spec, alloc)


def write_project(spec: Spec, alloc: Allocation, secrets: dict[str, str], project: Path) -> None:
    """Write the rendered lab into the directory `project` as `compose.yml` and `.env`.

    Creates the directory. `.env` holds the secrets and has mode 0600. `docker compose`
    run in `project` finds both files.
    """
    doc, dotenv = render_project(spec, alloc, secrets)
    project.mkdir(parents=True, exist_ok=True)
    write_atomic(project / "compose.yml", yaml.safe_dump(doc, sort_keys=False))
    # write_atomic creates the file with mode 0600.
    write_atomic(project / ".env", _dotenv(dotenv))


def destroy(runner: Runner, d: Path, env: dict[str, str] | None) -> None:
    """Remove the lab's containers, networks and volumes. Raises RunError when Compose fails.

    Does nothing when `deploy` never wrote the project.
    """
    if has_project(d):
        runner.run(_compose(_project(d), "down", "-v", "--remove-orphans"), env=env)
