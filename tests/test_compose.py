# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from olab import cli
from olab import compose as compose_module
from olab.allocate import PORT_BLOCK_SIZE, allocate_compose
from olab.compose import (
    check_spec,
    cpu_probe_image,
    deploy,
    endpoints,
    published,
    render_project,
)
from olab.config import ProviderConfig
from olab.kinds import KINDS
from olab.spec import SpecError, load_spec
from tests.helpers import FakeRunner

FIXTURE = Path(__file__).parent / "fixtures" / "compose-core-single.yml"
KAFKA_FIXTURE = Path(__file__).parent / "fixtures" / "compose-minion-kafka.yml"
FLOWS_FIXTURE = Path(__file__).parent / "fixtures" / "compose-flows.yml"
CATALOG = Path(__file__).parent.parent / "catalog"
SECRETS = {
    "postgres_password": "pw-postgres-1",
    "opennms_datasource_db_password": "pw-onms-db-2",
}


def _compose():
    return ProviderConfig(name="compose", jump_host=None, mgmt=None)


def _spec(tmp_path, mutate=None, fixture=FIXTURE):
    """A fixture, compose-core-single by default, with `mutate(data)` applied to its YAML."""
    if mutate is None:
        return load_spec(fixture)
    data = yaml.safe_load(fixture.read_text())
    mutate(data)
    path = tmp_path / "spec.yml"
    path.write_text(yaml.safe_dump(data))
    return load_spec(path)


def _render(tmp_path, mutate=None, fixture=FIXTURE):
    spec = _spec(tmp_path, mutate, fixture)
    alloc = allocate_compose(spec, _compose(), tmp_path / "state")
    doc, env = render_project(spec, alloc, SECRETS)
    return spec, alloc, doc, env


def _refused(spec) -> str:
    with pytest.raises(SpecError) as e:
        check_spec(spec)
    return e.value.path


def _file(doc, service: str, name: str) -> str:
    """The content of the overlay file `name` that `service` mounts."""
    targets = {m["target"]: m["source"] for m in doc["services"][service]["configs"]}
    target = next(t for t in targets if t.endswith(f"/{name}"))
    return doc["configs"][targets[target]]["content"]


def _java_opts(doc) -> list[str]:
    return doc["services"]["core"]["environment"]["JAVA_OPTS"].split()


@pytest.mark.parametrize("fixture", [FIXTURE, KAFKA_FIXTURE, FLOWS_FIXTURE], ids=lambda p: p.stem)
def test_lab_output_is_unchanged(tmp_path, fixture):
    """A change here changes every lab on its next `olab up`, so it must be meant."""
    _, _, doc, _ = _render(tmp_path, fixture=fixture)
    golden = (fixture.parent / "rendered" / f"{fixture.stem}.golden").read_text()
    body = "".join(golden.splitlines(keepends=True)[2:])
    assert yaml.safe_dump(doc, sort_keys=False) == body


def test_refuses_gateway():
    assert _refused(load_spec(CATALOG / "core-kafka-gateway.yml")) == "components.gw.kind"


def test_refuses_measurement(tmp_path):
    spec = _spec(tmp_path, lambda d: d.update(measurement=True))
    assert _refused(spec) == "measurement"


def test_refuses_external(tmp_path):
    host = {"address": "192.0.2.50", "user": "ops"}
    spec = _spec(tmp_path, lambda d: d.update(external={"probe": host}))
    assert _refused(spec) == "external.probe"


def test_refuses_post_deploy(tmp_path):
    spec = _spec(tmp_path, lambda d: d.update(post_deploy=["extra.yml"]))
    assert _refused(spec) == "post_deploy[0]"


def test_refuses_monitoring_kind(tmp_path):
    monitor = {"kind": "monitoring", "version": "1", "resources": {"cpu": 1, "memory": "1Gi"}}
    spec = _spec(
        tmp_path, lambda d: d["components"].update(monitor={**monitor, "networks": ["db"]})
    )
    assert _refused(spec) == "components.monitor.kind"


def test_refuses_unknown_var(tmp_path):
    def mutate(d):
        d["components"]["core"]["vars"] = {"kafka_url": "192.0.2.9:9092"}

    assert _refused(_spec(tmp_path, mutate)) == "components.core.vars.kafka_url"


def test_refuses_unknown_jvm_key(tmp_path):
    def mutate(d):
        d["components"]["core"]["vars"] = {"opennms_jvm_conf": {"PYROSCOPE_AGENT_ENABLED": 1}}

    path = _refused(_spec(tmp_path, mutate))
    assert path == "components.core.vars.opennms_jvm_conf.PYROSCOPE_AGENT_ENABLED"


def _heap(tmp_path, key, value):
    def mutate(d):
        d["components"]["core"]["vars"] = {"opennms_jvm_conf": {key: value}}

    return _spec(tmp_path, mutate)


@pytest.mark.parametrize("key", ["JAVA_HEAP_SIZE", "JAVA_INITIAL_HEAP_SIZE"])
@pytest.mark.parametrize("value", ["4g", 0, True, "-1", "²", "٢٠٤٨"])
def test_refuses_heap_that_is_not_mib(tmp_path, key, value):
    """The heap becomes -Xmx<value>m, so "4g" would fail minutes into `up --wait`."""
    with pytest.raises(SpecError) as e:
        check_spec(_heap(tmp_path, key, value))
    assert e.value.path == f"components.core.vars.opennms_jvm_conf.{key}"
    assert "MiB" in e.value.message


@pytest.mark.parametrize("value", [2048, "2048"])
def test_accepts_heap_in_mib(tmp_path, value):
    check_spec(_heap(tmp_path, "JAVA_HEAP_SIZE", value))


def test_refuses_non_mapping_var(tmp_path):
    def mutate(d):
        d["components"]["core"]["vars"] = {"opennms_jvm_conf": 4}

    with pytest.raises(SpecError) as e:
        check_spec(_spec(tmp_path, mutate))
    assert e.value.path == "components.core.vars.opennms_jvm_conf"
    assert e.value.message == "must be a mapping"


def test_refuses_database_version_without_major(tmp_path):
    def mutate(d):
        d["components"]["database"]["version"] = "latest"

    with pytest.raises(SpecError) as e:
        check_spec(_spec(tmp_path, mutate))
    assert e.value.path == "components.database.version"
    assert "major version" in e.value.message


@pytest.mark.parametrize("version", ["16", "17-alpine"])
def test_refuses_postgresql_below_18(tmp_path, version):
    """The data volume sits at /var/lib/postgresql, where only 18 and newer keep their data."""

    def mutate(d):
        d["components"]["database"]["version"] = version

    with pytest.raises(SpecError) as e:
        check_spec(_spec(tmp_path, mutate))
    assert e.value.path == "components.database.version"
    assert "18" in e.value.message


@pytest.mark.parametrize("version", ["18", "18-alpine", "19"])
def test_accepts_postgresql_18_and_newer(tmp_path, version):
    def mutate(d):
        d["components"]["database"]["version"] = version

    check_spec(_spec(tmp_path, mutate))


@pytest.mark.parametrize(
    "version",
    [
        "$TAG",
        "${TAG}",
        "36.0.6 rc",
        "36/latest",
        "-1",
        ".1",
        pytest.param("v" * 129, id="129-chars"),
    ],
)
def test_refuses_version_that_is_no_image_tag(tmp_path, version):
    # Compose would interpolate $TAG in the image line.
    def mutate(d):
        d["components"]["core"]["version"] = version

    with pytest.raises(SpecError) as e:
        check_spec(_spec(tmp_path, mutate))
    assert e.value.path == "components.core.version"
    assert "image tag" in e.value.message


@pytest.mark.parametrize(
    "version", ["36.0.6", "18-alpine", "latest", "_x", pytest.param("v" * 128, id="128-chars")]
)
def test_accepts_version_that_is_an_image_tag(tmp_path, version):
    def mutate(d):
        d["components"]["core"]["version"] = version

    check_spec(_spec(tmp_path, mutate))


def test_database_image_tag_with_suffix(tmp_path):
    """A tag such as 18-alpine is a natural image tag, and its major still bounds the Core."""

    def mutate(d):
        d["components"]["database"]["version"] = "18-alpine"

    spec, _, doc, _ = _render(tmp_path, mutate)
    check_spec(spec)
    assert doc["services"]["database"]["image"].endswith(":18-alpine")
    tool_opts = doc["services"]["core"]["environment"]["JAVA_TOOL_OPTIONS"]
    assert "-Dopennms.postgresql.maxVersion=19.0" in tool_opts


def test_refuses_component_without_networks(tmp_path):
    lonely = {"kind": "nl6", "version": "0.41.0", "resources": {"cpu": 1, "memory": "1Gi"}}
    spec = _spec(tmp_path, lambda d: d["components"].update(lonely=lonely))
    assert _refused(spec) == "components.lonely.networks"


@pytest.mark.parametrize(
    ("name", "kind", "net"),
    [
        ("core-init", "nl6", "sim"),
        ("core-route", "victoriametrics", "db"),
        ("x-route-2", "nl6", "sim"),
    ],
)
def test_refuses_component_named_like_a_helper_service(tmp_path, name, kind, net):
    """`core-init` and `core-route` are the helper services of the node `core`."""
    comp = {"kind": kind, "version": "1.0.0", "resources": {"cpu": 1, "memory": "1Gi"}}
    spec = _spec(tmp_path, lambda d: d["components"].update({name: {**comp, "networks": [net]}}))
    assert _refused(spec) == f"components.{name}"


def _nl6_count(n):
    return lambda d: d["components"]["nl6"].update(count=n)


def test_accepts_lab_that_fills_its_port_block(tmp_path):
    # The core publishes one port, each nl6 one more.
    check_spec(_spec(tmp_path, _nl6_count(PORT_BLOCK_SIZE - 1)))


def test_refuses_lab_that_overflows_its_port_block(tmp_path):
    with pytest.raises(SpecError) as e:
        check_spec(_spec(tmp_path, _nl6_count(PORT_BLOCK_SIZE)))
    assert e.value.path == "components.nl6.count"
    assert f"at most {PORT_BLOCK_SIZE} ports" in e.value.message
    assert f"this lab needs {PORT_BLOCK_SIZE + 1}" in e.value.message


def test_accepts_heap_and_location_vars(tmp_path):
    def mutate(d):
        d["components"]["core"]["vars"] = {"opennms_jvm_conf": {"JAVA_HEAP_SIZE": 4096}}

    check_spec(_spec(tmp_path, mutate))


def test_accepts_catalog_spec():
    check_spec(load_spec(CATALOG / "compose-core-single.yml"))


def test_project_name_and_networks(tmp_path):
    _, alloc, doc, _ = _render(tmp_path)
    assert doc["name"] == "olab-compose-core-single"
    for net in ("db", "sim"):
        subnet = doc["networks"][net]["ipam"]["config"][0]["subnet"]
        assert subnet == str(alloc.networks[net].cidr)


def test_fixed_addresses(tmp_path):
    _, alloc, doc, _ = _render(tmp_path)
    for node in alloc.nodes:
        nets = doc["services"][node.key]["networks"]
        assert {n: v["ipv4_address"] for n, v in nets.items()} == {
            n: str(a) for n, a in node.internal.items()
        }


def test_limits(tmp_path):
    _, _, doc, _ = _render(tmp_path)
    limits = doc["services"]["core"]["deploy"]["resources"]["limits"]
    assert limits == {"cpus": "2", "memory": "6144M"}


def test_limits_follow_a_resized_spec(tmp_path):
    """A re-up reuses the stored allocation, so the limits must come from the spec."""
    # Through the same YAML round trip as the resized spec, which sorts the components.
    _, alloc, _, _ = _render(tmp_path, lambda d: None)

    def mutate(d):
        d["components"]["core"]["resources"] = {"cpu": 4, "memory": "10Gi"}

    spec = _spec(tmp_path, mutate)
    assert allocate_compose(spec, _compose(), tmp_path / "state") == alloc
    doc, _ = render_project(spec, alloc, SECRETS)
    limits = doc["services"]["core"]["deploy"]["resources"]["limits"]
    assert limits == {"cpus": "4", "memory": "10240M"}
    assert "-Xmx5120m" in _java_opts(doc)


def test_default_heap_is_half(tmp_path):
    _, _, doc, _ = _render(tmp_path)
    assert "-Xmx3072m" in _java_opts(doc)


def test_heap_var_wins(tmp_path):
    def mutate(d):
        d["components"]["core"]["vars"] = {
            "opennms_jvm_conf": {
                "JAVA_HEAP_SIZE": 4096,
                "JAVA_INITIAL_HEAP_SIZE": 2048,
                "ADDITIONAL_MANAGER_OPTIONS": "-XX:+UseZGC",
            }
        }

    _, _, doc, _ = _render(tmp_path, mutate)
    opts = _java_opts(doc)
    assert "-Xmx4096m" in opts
    assert "-Xmx3072m" not in opts
    assert "-Xms2048m" in opts
    assert opts[-1] == "-XX:+UseZGC"


def test_spec_value_reaches_compose_literally(tmp_path):
    """Compose interpolates `$`, so a spec value has each one doubled."""

    def mutate(d):
        d["components"]["core"]["vars"] = {
            "opennms_jvm_conf": {"ADDITIONAL_MANAGER_OPTIONS": "-Dfoo=$HOME"}
        }

    _, _, doc, _ = _render(tmp_path, mutate)
    assert _java_opts(doc)[-1] == "-Dfoo=$$HOME"


@pytest.mark.parametrize(
    ("fixture", "comp", "var", "cfg"),
    [
        (KAFKA_FIXTURE, "minion", "opennms_minion_controller", "org.opennms.minion.controller.cfg"),
        (
            FLOWS_FIXTURE,
            "sentinel",
            "opennms_sentinel_controller",
            "org.opennms.sentinel.controller.cfg",
        ),
    ],
)
def test_location_reaches_compose_literally(tmp_path, fixture, comp, var, cfg):
    def mutate(d):
        d["components"][comp]["vars"] = {var: {"location": "$HOME"}}

    _, _, doc, _ = _render(tmp_path, mutate, fixture)
    assert "location=$$HOME" in _file(doc, comp, cfg).splitlines()


@pytest.mark.parametrize("location", ["Fulda\nid=other", ["Fulda"], {"city": "Fulda"}])
def test_refuses_location_not_a_line_of_text(tmp_path, location):
    def mutate(d):
        d["components"]["minion"]["vars"] = {"opennms_minion_controller": {"location": location}}

    path = _refused(_spec(tmp_path, mutate, KAFKA_FIXTURE))
    assert path == "components.minion.vars.opennms_minion_controller.location"


def test_core_accepts_postgres_version(tmp_path):
    _, _, doc, _ = _render(tmp_path)
    tool_opts = doc["services"]["core"]["environment"]["JAVA_TOOL_OPTIONS"]
    assert tool_opts == "-Dopennms.postgresql.maxVersion=19.0"


def test_core_waits_for_database(tmp_path):
    _, _, doc, _ = _render(tmp_path)
    assert doc["services"]["core"]["depends_on"]["database"]["condition"] == "service_healthy"


def test_core_database_address(tmp_path):
    _, alloc, doc, _ = _render(tmp_path)
    db = next(n for n in alloc.nodes if n.key == "database")
    env = doc["services"]["core"]["environment"]
    assert env["POSTGRES_HOST"] == str(db.internal["db"])
    assert env["POSTGRES_PORT"] == "5432"


def test_core_credentials_from_init(tmp_path):
    _, _, doc, _ = _render(tmp_path)
    core, init = doc["services"]["core"], doc["services"]["core-init"]
    assert core["depends_on"]["core-init"]["condition"] == "service_completed_successfully"
    assert init["image"] == core["image"]
    etc = next(v for v in core["volumes"] if v["target"] == "/opt/opennms/etc")
    assert etc in init["volumes"]
    script = " ".join(init["entrypoint"] + init.get("command", []))
    assert "./scvcli set --from-stdin postgres-admin postgres" in script
    assert "./scvcli set --from-stdin postgres opennms" in script


def test_ports_localhost_only(tmp_path):
    spec, alloc, doc, _ = _render(tmp_path)
    ports = [p for s in doc["services"].values() for p in s.get("ports", [])]
    assert ports
    assert all(p.startswith("127.0.0.1:") for p in ports)
    hosts = sorted(int(p.split(":")[1]) for p in ports)
    assert hosts == [18000 + i for i in range(len(ports))]
    assert doc["services"]["core"]["ports"] == ["127.0.0.1:18000:8980"]
    assert published(spec, alloc) == {"core": {"web": 18000}, "nl6": {"api": 18001}}


def test_no_bind_mounts(tmp_path):
    _, _, doc, _ = _render(tmp_path)
    for svc in doc["services"].values():
        for vol in svc.get("volumes", []):
            assert vol["type"] == "volume"
            assert not vol["source"].startswith(("/", ".", "~"))
    assert doc["configs"]
    for config in doc["configs"].values():
        assert set(config) == {"content"}


def test_named_volumes_are_declared(tmp_path):
    """Compose refuses a service volume that the top-level `volumes` map does not name."""
    _, _, doc, _ = _render(tmp_path)
    sources = {v["source"] for s in doc["services"].values() for v in s.get("volumes", [])}
    assert sources
    assert set(doc["volumes"]) == sources


def test_no_secret_in_document(tmp_path):
    _, _, doc, env = _render(tmp_path)
    text = yaml.safe_dump(doc)
    for value in SECRETS.values():
        assert value not in text
        assert value in env.values()


def test_nl6_privileges(tmp_path):
    _, _, doc, _ = _render(tmp_path)
    nl6 = doc["services"]["nl6"]
    assert nl6["image"] == "ghcr.io/labmonkeys-space/nl6:v0.41.0"
    # The smallest set that works: without SYS_ADMIN nl6 exits, it cannot create its netns.
    assert nl6["cap_add"] == ["NET_ADMIN", "SYS_ADMIN"]
    assert nl6["devices"] == ["/dev/net/tun"]
    assert nl6["security_opt"] == ["apparmor=unconfined"]
    assert "privileged" not in nl6
    assert nl6["sysctls"] == {"net.ipv4.ip_forward": 1}


def test_route_to_nl6(tmp_path):
    _, alloc, doc, _ = _render(tmp_path)
    nl6 = next(n for n in alloc.nodes if n.key == "nl6")
    via = str(nl6.internal["sim"])
    helper = doc["services"]["core-route"]
    # Pinned by digest, which Renovate moves with the tag.
    assert re.fullmatch(r"busybox:[\w.]+@sha256:[0-9a-f]{64}", helper["image"])
    assert helper["network_mode"] == "service:core"
    assert helper["cap_add"] == ["NET_ADMIN"]
    assert helper["depends_on"] == {"core": {"condition": "service_started", "restart": True}}
    assert helper["restart"] == "no"
    assert f"ip route replace 10.42.0.0/16 via {via}" in helper["command"][-1]
    # `--wait` fails on a service that exits, even with 0, unless another service
    # waits for its completion; so the helper stays up and its health is the route.
    assert helper["command"][-1].endswith("exec sleep infinity")
    assert f"ip route show 10.42.0.0/16 | grep -q 'via {via} '" in helper["healthcheck"]["test"][-1]
    assert "nl6-route" not in doc["services"]
    assert "database-route" not in doc["services"]


def test_route_helper_image_is_tracked(tmp_path):
    """Renovate's manager for compose.py finds the helper's tag and digest."""
    _, _, doc, _ = _render(tmp_path)
    renovate = json.loads((CATALOG.parent / "renovate.json").read_text())
    [manager] = [m for m in renovate["customManagers"] if "compose" in m["managerFilePatterns"][0]]
    [match] = manager["matchStrings"]
    # Renovate's named groups use the (?<name>...) syntax; Python spells it (?P<name>...).
    source = (CATALOG.parent / "olab" / "compose.py").read_text()
    found = re.search(match.replace("(?<", "(?P<"), source)
    assert found and found[0].strip('"') == doc["services"]["core-route"]["image"]
    assert re.search(manager["managerFilePatterns"][0].strip("/"), "olab/compose.py")


def test_two_routes_get_two_helpers(tmp_path):
    def mutate(d):
        d["components"]["core"]["routes"].append({"via": "nl6", "to": "198.51.100.0/24"})

    _, _, doc, _ = _render(tmp_path, mutate)
    assert "ip route replace 10.42.0.0/16 " in doc["services"]["core-route"]["command"][-1]
    second = doc["services"]["core-route-2"]["command"][-1]
    assert "ip route replace 198.51.100.0/24 " in second


def test_no_restart_policy_on_routed_service(tmp_path):
    _, _, doc, _ = _render(tmp_path)
    assert "restart" not in doc["services"]["core"]


def test_endpoints(tmp_path):
    spec, alloc, _, _ = _render(tmp_path)
    data = endpoints(spec, alloc)
    assert data["provider"] == "compose"
    assert data["jump_host"] is None
    assert data["measurement"] is False
    assert data["external"] == {}
    core = data["components"]["core"]
    node = next(n for n in alloc.nodes if n.key == "core")
    assert core["hosts"] == [
        {"name": node.hostname, "networks": {k: str(v) for k, v in node.internal.items()}}
    ]
    assert core["ports"] == {"web": 8980}
    assert core["urls"] == {"opennms": "http://127.0.0.1:18000/opennms/"}
    assert data["components"]["nl6"]["urls"] == {"nl6": "http://127.0.0.1:18001/"}
    assert "urls" not in data["components"]["database"]


def test_endpoints_sim_network(tmp_path):
    spec, alloc, _, _ = _render(tmp_path)
    data = endpoints(spec, alloc)["components"]
    assert data["nl6"]["sim_network"] == "10.42.0.0/16"
    assert "sim_network" not in data["core"]


def test_deploy_writes_project_and_runs_compose(tmp_path):
    spec = _spec(tmp_path)
    alloc = allocate_compose(spec, _compose(), tmp_path / "state")
    d = tmp_path / "dep"
    d.mkdir()
    r = FakeRunner()
    data = deploy(r, spec, alloc, d, {"PATH": "/usr/bin"})
    project = d / "compose"
    assert r.calls == [
        (
            [
                "docker", "compose", "--project-directory", str(project),
                "up", "-d", "--wait", "--remove-orphans",
            ],
            {"PATH": "/usr/bin"},
            None,
        )
    ]  # fmt: skip
    doc = yaml.safe_load((project / "compose.yml").read_text())
    assert doc["name"] == "olab-compose-core-single"
    dotenv = project / ".env"
    assert dotenv.stat().st_mode & 0o777 == 0o600
    secrets = json.loads((d / "secrets.json").read_text())
    assert f"POSTGRES_PASSWORD='{secrets['postgres_password']}'" in dotenv.read_text()
    assert data == endpoints(spec, alloc)


def test_summary_compose(tmp_path):
    spec, alloc, _, _ = _render(tmp_path)
    out = cli._summary(endpoints(spec, alloc), alloc)
    assert out.splitlines()[0] == "compose-core-single is up on compose"
    assert "jump host" not in out
    assert "http://127.0.0.1:18000/opennms/" in out


def test_overlay_files_writable_by_owner(tmp_path):
    """The Core's entrypoint copies the overlay into etc with its mode, and the installer
    refuses an etc file its user cannot write. Compose mounts configs read-only by default."""
    _, _, doc, _ = _render(tmp_path)
    mounts = doc["services"]["core"]["configs"]
    assert mounts
    assert all(m["mode"] == "0644" for m in mounts)


def test_accepts_kafka_catalog_spec():
    check_spec(load_spec(CATALOG / "compose-minion-kafka.yml"))


def test_minion_bootstrap_servers(tmp_path):
    _, alloc, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    kafka = next(n for n in alloc.nodes if n.key == "kafka")
    cfg = _file(doc, "minion", "org.opennms.core.ipc.kafka.cfg")
    assert f"bootstrap.servers={kafka.internal['msgbus']}:9092" in cfg.splitlines()


def test_minion_location_default(tmp_path):
    _, alloc, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    minion = next(n for n in alloc.nodes if n.key == "minion")
    lines = _file(doc, "minion", "org.opennms.minion.controller.cfg").splitlines()
    assert "location=minion" in lines
    assert f"id={minion.hostname}" in lines


def test_minion_location_var(tmp_path):
    def mutate(d):
        d["components"]["minion"]["vars"] = {"opennms_minion_controller": {"location": "Fulda"}}

    spec, _, doc, _ = _render(tmp_path, mutate, KAFKA_FIXTURE)
    check_spec(spec)
    lines = _file(doc, "minion", "org.opennms.minion.controller.cfg").splitlines()
    assert "location=Fulda" in lines


def test_minion_refuses_controller_id(tmp_path):
    def mutate(d):
        d["components"]["minion"]["vars"] = {"opennms_minion_controller": {"id": "m1"}}

    path = _refused(_spec(tmp_path, mutate, KAFKA_FIXTURE))
    assert path == "components.minion.vars.opennms_minion_controller.id"


def test_minion_uses_kafka_ipc(tmp_path):
    _, _, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    assert _file(doc, "minion", "kafka.boot") == "opennms-core-ipc-kafka\n"
    assert _file(doc, "minion", "disable-activemq.boot") == "!minion-jms\n!opennms-core-ipc-jms\n"
    assert doc["services"]["minion"]["image"] == "opennms/minion:37.0.0"


def test_minion_listens_for_flows_on_9999(tmp_path):
    """As the Minion package does on a VM: one UDP port for every flow protocol."""
    _, _, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    env = doc["services"]["minion"]["environment"]
    assert env["FLOWS_LISTENER_ENABLED"] == "true"
    assert env["FLOWS_PORT"] == "9999"


def test_minion_heap_is_half(tmp_path):
    _, _, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    env = doc["services"]["minion"]["environment"]
    assert env["JAVA_MIN_MEM"] == env["JAVA_MAX_MEM"] == "2048m"


def test_minion_waits_for_kafka_and_core(tmp_path):
    _, _, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    assert doc["services"]["minion"]["depends_on"] == {
        "kafka": {"condition": "service_healthy"},
        "core": {"condition": "service_healthy"},
    }


def test_core_waits_for_kafka(tmp_path):
    _, _, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    depends_on = doc["services"]["core"]["depends_on"]
    assert depends_on["kafka"] == {"condition": "service_healthy"}


def test_core_kafka_features(tmp_path):
    _, alloc, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    kafka = next(n for n in alloc.nodes if n.key == "kafka")
    lines = _file(doc, "core", "kafka.properties").splitlines()
    assert "org.opennms.core.ipc.strategy=kafka" in lines
    assert "org.opennms.activemq.broker.disable=True" in lines
    assert f"org.opennms.core.ipc.kafka.bootstrap.servers={kafka.internal['msgbus']}:9092" in lines


def test_core_without_kafka_has_no_kafka_properties(tmp_path):
    _, _, doc, _ = _render(tmp_path)
    assert not any(
        m["target"].endswith("/kafka.properties") for m in doc["services"]["core"]["configs"]
    )


def test_kafka_broker(tmp_path):
    _, alloc, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    kafka = next(n for n in alloc.nodes if n.key == "kafka")
    service = doc["services"]["kafka"]
    assert service["image"] == "apache/kafka:4.4.0"
    lines = _file(doc, "kafka", "server.properties").splitlines()
    assert "process.roles=broker,controller" in lines
    assert f"advertised.listeners=PLAINTEXT://{kafka.internal['msgbus']}:9092" in lines
    assert "log.dirs=/var/lib/kafka/data" in lines
    assert {"type": "volume", "source": "kafka-data", "target": "/var/lib/kafka/data"} in service[
        "volumes"
    ]
    assert service["environment"]["KAFKA_HEAP_OPTS"] == "-Xms1024m -Xmx1024m"


def test_kafka_healthy_once_broker_answers(tmp_path):
    """An open port is not enough: KRaft listens on 9092 before the broker serves requests."""
    _, _, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    kind, command = doc["services"]["kafka"]["healthcheck"]["test"]
    assert kind == "CMD-SHELL"
    probe = "/opt/kafka/bin/kafka-broker-api-versions.sh --bootstrap-server localhost:9092"
    assert probe in command
    # The tool's JVM would otherwise take the broker's heap settings.
    assert command.startswith("KAFKA_HEAP_OPTS=-Xmx128m ")


def test_route_on_minion(tmp_path):
    _, alloc, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    nl6 = next(n for n in alloc.nodes if n.key == "nl6")
    helper = doc["services"]["minion-route"]
    assert helper["network_mode"] == "service:minion"
    assert f"via {nl6.internal['sim']}" in helper["command"][-1]
    assert "core-route" not in doc["services"]
    assert "restart" not in doc["services"]["minion"]


def test_kafka_lab_fits_fourteen_gib():
    spec = load_spec(CATALOG / "compose-minion-kafka.yml")
    assert sum(c.size.memory_mib * c.count for c in spec.components.values()) == 14 * 1024


def _address(alloc, key: str, net: str) -> str:
    return str(next(n for n in alloc.nodes if n.key == key).internal[net])


def _with_mimir(d):
    """compose-flows with a Mimir in place of VictoriaMetrics."""
    d["components"]["metrics"].update(kind="mimir", version="3.2.7")


def test_accepts_flows_catalog_spec():
    check_spec(load_spec(CATALOG / "compose-flows.yml"))


def test_flows_lab_fits_twenty_gib():
    spec = load_spec(CATALOG / "compose-flows.yml")
    assert sum(c.size.memory_mib * c.count for c in spec.components.values()) == 20 * 1024


def test_sentinel_persists_flows_to_es(tmp_path):
    _, alloc, doc, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    es = _address(alloc, "elasticsearch", "es")
    cfg = _file(doc, "sentinel", "org.opennms.features.flows.persistence.elastic.cfg")
    assert f"elasticUrl=http://{es}:9200" in cfg.splitlines()
    sentinel = doc["services"]["sentinel"]
    assert sentinel["image"] == "opennms/sentinel:37.0.0"
    assert sentinel["environment"]["SENTINEL_FLOWS_ENABLED"] == "true"
    assert sentinel["environment"]["SENTINEL_IPC"] == "kafka"


def test_sentinel_health_has_its_rest_service(tmp_path):
    """/health.sh asks the health REST service, which the image does not boot by itself."""
    _, _, doc, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    assert doc["services"]["sentinel"]["healthcheck"]["test"] == ["CMD", "/health.sh"]
    assert _file(doc, "sentinel", "health.boot") == "opennms-health-rest-service\n"


def test_sentinel_consumes_from_kafka(tmp_path):
    _, alloc, doc, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    kafka = _address(alloc, "kafka", "msgbus")
    for name in (
        "org.opennms.core.ipc.sink.kafka.cfg",
        "org.opennms.core.ipc.sink.kafka.consumer.cfg",
    ):
        lines = _file(doc, "sentinel", name).splitlines()
        assert f"bootstrap.servers={kafka}:9092" in lines
        assert "group.id=OpenNMS" in lines


def test_sentinel_adapters_for_every_flow_protocol(tmp_path):
    _, _, doc, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    ipfix = _file(doc, "sentinel", "org.opennms.features.telemetry.adapters-ipfix.cfg")
    assert "name=IPFIX" in ipfix.splitlines()
    for name in ("netflow5", "netflow9", "sflow"):
        assert _file(doc, "sentinel", f"org.opennms.features.telemetry.adapters-{name}.cfg")


def test_sentinel_database_credentials_from_secrets(tmp_path):
    _, alloc, doc, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    env = doc["services"]["sentinel"]["environment"]
    assert env["POSTGRES_HOST"] == _address(alloc, "database", "db")
    assert env["POSTGRES_PORT"] == "5432"
    assert env["POSTGRES_USER"] == "opennms"
    assert env["POSTGRES_DB"] == "opennms"
    assert env["POSTGRES_PASSWORD"] == "${OPENNMS_DATASOURCE_DB_PASSWORD}"


def test_sentinel_location_and_heap(tmp_path):
    def mutate(d):
        d["components"]["sentinel"]["vars"] = {"opennms_sentinel_controller": {"location": "Fulda"}}

    spec, alloc, doc, _ = _render(tmp_path, mutate, FLOWS_FIXTURE)
    check_spec(spec)
    sentinel = next(n for n in alloc.nodes if n.key == "sentinel")
    lines = _file(doc, "sentinel", "org.opennms.sentinel.controller.cfg").splitlines()
    assert "location=Fulda" in lines
    assert f"id={sentinel.hostname}" in lines
    env = doc["services"]["sentinel"]["environment"]
    assert env["JAVA_MIN_MEM"] == env["JAVA_MAX_MEM"] == "2048m"


def test_sentinel_waits_for_core(tmp_path):
    _, _, doc, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    assert doc["services"]["sentinel"]["depends_on"] == {
        "database": {"condition": "service_healthy"},
        "kafka": {"condition": "service_healthy"},
        "elasticsearch": {"condition": "service_healthy"},
        "core": {"condition": "service_healthy"},
    }


def test_core_leaves_flows_to_sentinel(tmp_path):
    _, alloc, doc, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    es = _address(alloc, "elasticsearch", "es")
    cfg = _file(doc, "core", "org.opennms.features.flows.persistence.elastic.cfg")
    assert f"elasticUrl=http://{es}:9200" in cfg.splitlines()
    # The Core reads flows from Elasticsearch, but its telemetryd consumes none.
    script = doc["services"]["core-init"]["command"][-1]
    assert "telemetryd-configuration.xml" in script


def test_core_without_sentinel_keeps_flow_adapters(tmp_path):
    _, _, doc, _ = _render(tmp_path, lambda d: d["components"].pop("sentinel"), FLOWS_FIXTURE)
    assert "telemetryd-configuration.xml" not in doc["services"]["core-init"]["command"][-1]


def test_core_writes_to_victoriametrics(tmp_path):
    _, alloc, doc, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    vm = _address(alloc, "metrics", "metrics")
    lines = _file(doc, "core", "org.opennms.plugins.tss.prometheus.cfg").splitlines()
    assert f"writeUrl=http://{vm}:8428/api/v1/write" in lines
    assert f"readUrl=http://{vm}:8428/prometheus/api/v1" in lines
    strategy = _file(doc, "core", "timeseries.properties").splitlines()
    assert "org.opennms.timeseries.strategy=integration" in strategy
    boot = _file(doc, "core", "tss-prometheus.boot")
    assert boot == "opennms-plugins-prometheus-remotewrite\n"
    assert doc["services"]["core"]["depends_on"]["metrics"] == {"condition": "service_healthy"}
    service = doc["services"]["metrics"]
    assert service["image"] == "victoriametrics/victoria-metrics:v1.155.0"


def test_core_downloads_remotewrite_plugin(tmp_path):
    """The plugin comes from its release, the same file the opennms_core role installs."""
    _, _, doc, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    core, init = doc["services"]["core"], doc["services"]["core-init"]
    script = init["command"][-1]
    assert (
        "https://github.com/OpenNMS-Plugins/opennms-prometheus-remotewrite-plugin/releases/"
        "download/v2.2.0/opennms-prometheus-remotewrite-plugin.kar"
    ) in script
    deploy_dir = next(v for v in core["volumes"] if v["target"] == "/opt/opennms/deploy")
    assert deploy_dir in init["volumes"]
    # The download needs a network; the lab's own networks do not reach the internet.
    assert init["network_mode"] == "bridge"


def _run_kar_script(tmp_path, served: str, pinned: str | None = None):
    """Run the remote write plugin script against `tmp_path`/deploy, with a curl that
    serves `served`. `pinned` replaces the script's sha256, by default with the one of
    `served`. Returns the deploy directory and the completed process."""
    import hashlib
    import subprocess

    from olab.compose import _REMOTEWRITE_KAR_SCRIPT, _REMOTEWRITE_SHA256

    deploy_dir = tmp_path / "deploy"
    deploy_dir.mkdir(exist_ok=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    curl = bin_dir / "curl"
    curl.write_text(
        f'#!/bin/sh\nwhile [ "$1" != -o ]; do shift; done\nprintf %s {served!r} > "$2"\n'
    )
    curl.chmod(0o755)
    pinned = pinned or hashlib.sha256(served.encode()).hexdigest()
    # Compose turns $$ into $; the test runs the script as the container would see it.
    script = (
        _REMOTEWRITE_KAR_SCRIPT.replace("$$", "$")
        .replace("/opt/opennms/deploy", str(deploy_dir))
        .replace(_REMOTEWRITE_SHA256, pinned)
    )
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin:/sbin"}
    return deploy_dir, subprocess.run(["sh", "-ec", script], env=env, capture_output=True)


def test_remotewrite_plugin_bump_replaces_the_old_kar(tmp_path):
    """Like the opennms_core role: the file names its version and other versions go."""
    from olab.compose import _REMOTEWRITE_VERSION

    deploy_dir = tmp_path / "deploy"
    deploy_dir.mkdir()
    (deploy_dir / "opennms-prometheus-remotewrite-plugin-0.9.0.kar").write_text("old")
    (deploy_dir / "README").write_text("keep")
    _, run = _run_kar_script(tmp_path, "plugin bytes")
    assert run.returncode == 0, run.stderr
    kar = f"opennms-prometheus-remotewrite-plugin-{_REMOTEWRITE_VERSION}.kar"
    assert sorted(p.name for p in deploy_dir.iterdir()) == ["README", kar]
    assert (deploy_dir / kar).read_text() == "plugin bytes"


def test_remotewrite_plugin_with_another_checksum_is_not_deployed(tmp_path):
    """A download that does not match the pinned sha256 fails the init and leaves nothing
    for Karaf, so the next `olab up` downloads again."""
    deploy_dir, run = _run_kar_script(tmp_path, "tampered", pinned="0" * 64)
    assert run.returncode != 0
    assert list(deploy_dir.iterdir()) == []


def test_remotewrite_plugin_pins_the_release_checksum():
    from olab.compose import _REMOTEWRITE_KAR_SCRIPT, _REMOTEWRITE_SHA256

    assert re.fullmatch(r"[0-9a-f]{64}", _REMOTEWRITE_SHA256)
    assert _REMOTEWRITE_KAR_SCRIPT.index("sha256sum -c") < _REMOTEWRITE_KAR_SCRIPT.index("mv ")


def test_core_without_store_has_no_network_init(tmp_path):
    _, _, doc, _ = _render(tmp_path, fixture=KAFKA_FIXTURE)
    init = doc["services"]["core-init"]
    assert init["network_mode"] == "none"
    assert ".kar" not in init["command"][-1]


def test_elasticsearch_single_node(tmp_path):
    _, _, doc, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    es = doc["services"]["elasticsearch"]
    assert es["image"] == "docker.elastic.co/elasticsearch/elasticsearch:8.18.2"
    env = es["environment"]
    assert env["discovery.type"] == "single-node"
    assert env["xpack.security.enabled"] == "false"
    assert env["ES_JAVA_OPTS"] == "-Xms1024m -Xmx1024m"
    assert "healthcheck" in es


def test_flows_endpoints(tmp_path):
    spec, alloc, _, _ = _render(tmp_path, fixture=FLOWS_FIXTURE)
    ports = published(spec, alloc)
    data = endpoints(spec, alloc)["components"]
    es = ports["elasticsearch"]["http"]
    assert data["elasticsearch"]["urls"] == {"elasticsearch": f"http://127.0.0.1:{es}/"}
    vm = ports["metrics"]["http"]
    assert data["metrics"]["urls"] == {"victoriametrics": f"http://127.0.0.1:{vm}/vmui/"}


def test_mimir_renders(tmp_path):
    spec, alloc, doc, _ = _render(tmp_path, _with_mimir, FLOWS_FIXTURE)
    check_spec(spec)
    mimir = _address(alloc, "metrics", "metrics")
    lines = _file(doc, "core", "org.opennms.plugins.tss.prometheus.cfg").splitlines()
    assert f"writeUrl=http://{mimir}:8080/api/v1/push" in lines
    assert f"readUrl=http://{mimir}:8080/prometheus/api/v1" in lines
    service = doc["services"]["metrics"]
    assert service["image"] == "grafana/mimir:3.2.7"
    text = _file(doc, "metrics", "mimir.yaml")
    assert "&id" not in text
    config = yaml.safe_load(text)
    assert config["server"]["http_listen_port"] == 8080
    assert config["multitenancy_enabled"] is False
    assert config["ingester"]["ring"]["instance_addr"] == mimir
    # The image has no shell for a healthcheck, so the Core waits for it to start.
    assert "healthcheck" not in service
    assert doc["services"]["core"]["depends_on"]["metrics"] == {"condition": "service_started"}


def test_mimir_names_the_address_the_core_reaches(tmp_path):
    """On more than one network, Mimir's rings name the address on the Core's network."""

    def mutate(d):
        _with_mimir(d)
        d["components"]["metrics"]["networks"] = ["sim", "metrics"]

    _, alloc, doc, _ = _render(tmp_path, mutate, FLOWS_FIXTURE)
    addr = _address(alloc, "metrics", "metrics")
    assert addr != _address(alloc, "metrics", "sim")
    config = yaml.safe_load(_file(doc, "metrics", "mimir.yaml"))
    assert config["ingester"]["ring"]["instance_addr"] == addr
    assert config["memberlist"]["advertise_addr"] == addr


def test_cpu_probe_image_is_the_core_image():
    assert cpu_probe_image(load_spec(FIXTURE)) == "opennms/horizon:37.0.0"


def test_cpu_probe_image_is_the_first_opennms_component(tmp_path):
    """Any OpenNMS image will do, as they share a base: the first in spec order is probed."""

    data = yaml.safe_load(KAFKA_FIXTURE.read_text())
    comps = data["components"]
    minion = next(k for k, c in comps.items() if c["kind"] == "opennms-minion")
    comps[minion]["version"] = "36.0.5"
    data["components"] = {minion: comps.pop(minion), **comps}
    path = tmp_path / "spec.yml"
    # Unsorted, as `_spec` would sort the Minion back behind the Core.
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    assert cpu_probe_image(load_spec(path)) == "opennms/minion:36.0.5"


def test_cpu_probe_image_none_without_opennms(tmp_path):
    def database_only(data):
        data["components"] = {"database": data["components"]["database"]}

    assert cpu_probe_image(_spec(tmp_path, database_only)) == ""


def test_endpoints_match_the_golden_file(tmp_path):
    spec, alloc, _, _ = _render(tmp_path)
    data = endpoints(spec, alloc)
    data["olab"] = "VERSION"
    want = (Path(__file__).parent / "fixtures" / "compose-core-single.endpoints.json").read_text()
    assert json.dumps(data, indent=2) + "\n" == want


def test_endpoints_share_the_envelope_of_vm_labs(tmp_path):
    """web.py and the summary read the same top-level keys for every provider."""
    vm = json.loads((Path(__file__).parent / "fixtures" / "core-single.endpoints.json").read_text())
    spec, alloc, _, _ = _render(tmp_path)
    assert list(endpoints(spec, alloc)) == list(vm)


def test_overlay_files_with_one_basename_get_their_own_configs(tmp_path, monkeypatch):
    """A config is named by the node and the whole target path, so two files that share a
    basename in different directories cannot overwrite each other."""
    recipe = compose_module._RECIPES["nl6"]

    def two_files(spec, alloc, comp, node):
        part = recipe.container(spec, alloc, comp, node)
        files = {"/etc/a/x.cfg": "a\n", "/etc/b/x.cfg": "b\n"}
        return replace(part, files={**part.files, **files})

    monkeypatch.setitem(compose_module._RECIPES, "nl6", replace(recipe, container=two_files))
    _, _, doc, _ = _render(tmp_path)
    sources = {m["target"]: m["source"] for m in doc["services"]["nl6"]["configs"]}
    assert doc["configs"][sources["/etc/a/x.cfg"]]["content"] == "a\n"
    assert doc["configs"][sources["/etc/b/x.cfg"]]["content"] == "b\n"
    for name in doc["configs"]:
        assert re.fullmatch(r"[A-Za-z0-9._-]+", name), name


def test_every_kind_compose_runs_has_a_recipe():
    assert set(compose_module._RECIPES) == {n for n, k in KINDS.items() if "compose" in k.providers}
