# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Component kinds and the internal network segments a spec may use."""

from __future__ import annotations

from dataclasses import dataclass, field

# Internal network segments, each named after the traffic it carries.
# website/docs/reference/lab-specs/ lists them and olab/schema/spec-v2.json enforces them.
SEGMENTS: tuple[str, ...] = ("db", "msgbus", "sim", "es", "metrics")

# The providers that build a VM per node and run a kind's Ansible role on it.
VM_PROVIDERS = frozenset({"proxmox", "kvm", "vmware"})
# Every provider: the VM ones and compose, which runs a container per node from a recipe
# in olab/compose.py.
PROVIDERS = VM_PROVIDERS | {"compose"}
COMPOSE_ONLY = frozenset({"compose"})


@dataclass(frozen=True)
class Kind:
    name: str
    # The providers that run the kind. A spec with the kind is refused on any other.
    providers: frozenset[str]
    # What a VM provider needs, and only a kind on one has: the inventory group, the role
    # that installs the kind, and the role variable that receives the `version`.
    group: str = ""
    role: str = ""
    version_var: str = ""
    ports: dict[str, int] = field(default_factory=dict)
    routed_cidr_var: str | None = None
    routed_cidr_default: str | None = None
    default_disk_gb: int = 20
    max_count: int | None = None
    # The kind that brings the same software to the providers this one is not on.
    instead: str | None = None


KINDS: dict[str, Kind] = {
    "postgresql": Kind(
        name="postgresql",
        group="database",
        role="indigo423.opennms.stub_pgsql",
        version_var="pg_version",
        providers=PROVIDERS,
        ports={"postgresql": 5432},
        default_disk_gb=20,
    ),
    "opennms-core": Kind(
        name="opennms-core",
        group="core",
        role="indigo423.opennms.opennms_core",
        version_var="opennms_version",
        providers=PROVIDERS,
        # ansible-opennms v0.16.0 serves the web UI over HTTPS on 8443 with a self-signed
        # certificate, and keeps plain 8980 on the Core's loopback.
        ports={"web": 8443},
        default_disk_gb=40,
    ),
    "opennms-minion": Kind(
        name="opennms-minion",
        group="minion",
        role="indigo423.opennms.opennms_minion",
        version_var="opennms_version",
        providers=PROVIDERS,
        default_disk_gb=20,
    ),
    "opennms-sentinel": Kind(
        name="opennms-sentinel",
        group="sentinel",
        role="indigo423.opennms.opennms_sentinel",
        version_var="opennms_version",
        providers=PROVIDERS,
        default_disk_gb=20,
    ),
    "kafka": Kind(
        name="kafka",
        group="message_broker",
        role="indigo423.opennms.stub_kafka",
        version_var="kafka_version",
        providers=PROVIDERS,
        ports={"broker": 9092},
        default_disk_gb=50,
        max_count=1,
    ),
    "elasticsearch": Kind(
        name="elasticsearch",
        group="elasticsearch",
        role="indigo423.opennms.stub_elasticsearch",
        version_var="es_version",
        providers=PROVIDERS,
        ports={"http": 9200},
        default_disk_gb=50,
        max_count=1,
    ),
    "mimir": Kind(
        name="mimir",
        group="mimir",
        role="indigo423.opennms.stub_mimir",
        version_var="mimir_version",
        providers=PROVIDERS,
        ports={"http": 8080},
        default_disk_gb=50,
        max_count=1,
    ),
    "victoriametrics": Kind(
        name="victoriametrics",
        group="victoriametrics",
        role="indigo423.opennms.stub_victoriametrics",
        version_var="victoriametrics_version",
        providers=PROVIDERS,
        ports={"http": 8428},
        default_disk_gb=50,
        max_count=1,
    ),
    "nl6": Kind(
        name="nl6",
        group="net_sim",
        role="labmonkeys.nl6.nl6",
        version_var="nl6_version",
        providers=PROVIDERS,
        ports={"api": 8080},
        routed_cidr_var="nl6_sim_network",
        routed_cidr_default="10.42.0.0/16",
        default_disk_gb=20,
    ),
    "monitoring": Kind(
        name="monitoring",
        group="monitoring",
        role="olab_monitoring",
        version_var="olab_monitoring_version",
        providers=VM_PROVIDERS,
        ports={"https": 443},
        default_disk_gb=30,
        max_count=1,
    ),
    "gateway": Kind(
        name="gateway",
        group="gateway",
        role="olab_gateway",
        version_var="olab_gateway_version",
        providers=VM_PROVIDERS,
        ports={"https": 443},
        default_disk_gb=10,
        max_count=1,
    ),
    # The apps of the monitoring VM, one container each. Compose only: on a VM provider the
    # monitoring kind runs them all on one VM.
    "grafana": Kind(
        name="grafana",
        providers=COMPOSE_ONLY,
        ports={"web": 3000},
        max_count=1,
        instead="monitoring",
    ),
    "prometheus": Kind(
        name="prometheus",
        providers=COMPOSE_ONLY,
        ports={"web": 9090},
        max_count=1,
        instead="monitoring",
    ),
    "pyroscope": Kind(
        name="pyroscope",
        providers=COMPOSE_ONLY,
        ports={"web": 4040},
        max_count=1,
        instead="monitoring",
    ),
    "kafbat": Kind(
        name="kafbat",
        providers=COMPOSE_ONLY,
        ports={"web": 8081},
        max_count=1,
        instead="monitoring",
    ),
    "pgadmin": Kind(
        name="pgadmin",
        providers=COMPOSE_ONLY,
        ports={"web": 5050},
        max_count=1,
        instead="monitoring",
    ),
}
