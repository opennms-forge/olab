# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from ipaddress import IPv4Address, IPv4Interface
from pathlib import Path

import pytest
import yaml

from olab.spec import (
    SpecError,
    gateway_component,
    load_spec,
    monitoring_component,
    parse_spec,
)
from tests.helpers import write_modified

FIXTURE = Path(__file__).parent / "fixtures" / "core-single.yml"


def _load_modified(tmp_path, mutate):
    return load_spec(write_modified(tmp_path, mutate))


def _path_of(tmp_path, mutate):
    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, mutate)
    return ei.value.path


def test_loads_core_single():
    spec = load_spec(FIXTURE)
    assert list(spec.components) == ["database", "core", "nl6"]
    assert spec.components["core"].kind.name == "opennms-core"
    assert spec.components["core"].version == "37.0.0"
    assert spec.components["core"].count == 1
    assert spec.components["core"].routes[0].via == "nl6"
    assert spec.networks == ["db", "sim"]


def test_unknown_kind(tmp_path):
    def m(d):
        d["components"]["database"]["kind"] = "mysql"

    assert _path_of(tmp_path, m) == "components.database.kind"


def test_loads_parsed_size():
    spec = load_spec(FIXTURE)
    core = spec.components["core"]
    assert (core.size.memory_mib, core.size.vcpu, core.size.disk_gb) == (16384, 4, None)


def test_resources_with_disk(tmp_path):
    def m(d):
        d["components"]["core"]["resources"]["disk"] = "80Gi"

    assert _load_modified(tmp_path, m).components["core"].size.disk_gb == 80


def test_bad_memory_names_field(tmp_path):
    def m(d):
        d["components"]["core"]["resources"]["memory"] = "16G"

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == "components.core.resources.memory"
    assert "write 16Gi" in ei.value.message


@pytest.mark.parametrize("key", ["requests", "limits"])
def test_helm_resources_key_says_why(tmp_path, key):
    # A Helm chart's requests/limits do not carry over: a VM has one allocation.
    def m(d):
        d["components"]["core"]["resources"][key] = {"cpu": 2}

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == f"components.core.resources.{key}"
    assert "a VM has one fixed allocation" in ei.value.message


def test_resources_required(tmp_path):
    def m(d):
        del d["components"]["core"]["resources"]

    assert _path_of(tmp_path, m) == "components.core.resources"


def test_memory_required(tmp_path):
    def m(d):
        del d["components"]["core"]["resources"]["memory"]

    assert _path_of(tmp_path, m) == "components.core.resources.memory"


@pytest.mark.parametrize("keep_resources", [True, False])
def test_leftover_size_names_its_replacement(tmp_path, keep_resources):
    # A half-done upgrade: olab: 2 is set, but a component still has its size string.
    def m(d):
        d["components"]["core"]["size"] = "c4-m16"
        if not keep_resources:
            del d["components"]["core"]["resources"]

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == "components.core.size"
    assert ei.value.message == "was replaced by resources: {cpu: 4, memory: 16Gi}"


def test_leftover_size_that_is_not_format1_names_resources(tmp_path):
    def m(d):
        d["components"]["core"]["size"] = "xlarge"

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == "components.core.size"
    assert ei.value.message == "was replaced by resources, see the components reference"


def test_format1_spec_lists_each_replacement(tmp_path):
    def m(d):
        d["olab"] = 1
        for c in d["components"].values():
            c["size"] = "c2-m4-d50"
            del c["resources"]
        d["components"]["nl6"]["size"] = "xlarge"

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == "olab"
    assert "olab: 2" in ei.value.message
    assert (
        "components.core.size: c2-m4-d50 becomes resources: {cpu: 2, memory: 4Gi, disk: 50Gi}"
        in ei.value.message
    )
    assert "components.nl6.size: 'xlarge'" in ei.value.message


@pytest.mark.parametrize("version", [3, None])
def test_other_format_versions_get_the_schema_error(tmp_path, version):
    # The components carry format 1 sizes, so only the version decides which error shows.
    def m(d):
        if version is None:
            del d["olab"]
        else:
            d["olab"] = version
        for c in d["components"].values():
            c["size"] = "c2-m4"
            del c["resources"]

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert "format 1" not in ei.value.message


@pytest.mark.parametrize(
    ("components", "line"),
    [
        ([{"size": "c2-m4"}], None),
        ({"core": None}, None),
        ({"core": {"kind": "opennms-core"}}, None),
        ({"core": {"size": 4}}, "components.core.size: 4 is not a format 1 size"),
    ],
    ids=["components-a-list", "component-null", "component-without-size", "size-not-a-string"],
)
def test_format1_spec_of_any_shape_gets_the_format_error(tmp_path, components, line):
    def m(d):
        d["olab"] = 1
        d["components"] = components

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == "olab"
    assert ei.value.message.startswith("format 1 is no longer read")
    if line:
        assert line in ei.value.message


def test_disk_gb_field_is_rejected(tmp_path):
    def m(d):
        d["components"]["core"]["disk_gb"] = 80

    assert _path_of(tmp_path, m) == "components.core.disk_gb"


def test_unknown_route_target(tmp_path):
    def m(d):
        d["components"]["core"]["routes"] = [{"via": "nl7"}]

    assert _path_of(tmp_path, m) == "components.core.routes[0].via"


def test_route_via_component_without_routed_network_needs_to(tmp_path):
    def m(d):
        d["components"]["core"]["routes"] = [{"via": "database"}]

    assert _path_of(tmp_path, m) == "components.core.routes[0]"


def test_route_via_component_without_routed_network_with_to(tmp_path):
    def m(d):
        d["components"]["core"]["routes"] = [{"via": "database", "to": "198.51.100.0/24"}]

    spec = load_spec(write_modified(tmp_path, m))
    assert spec.components["core"].routes[0].to == "198.51.100.0/24"


def test_mgmt_not_listable(tmp_path):
    def m(d):
        d["components"]["core"]["networks"] = ["mgmt"]

    assert _path_of(tmp_path, m) == "components.core.networks[0]"


def test_bad_name(tmp_path):
    def m(d):
        d["name"] = "First_Lab"

    assert _path_of(tmp_path, m) == "name"


def test_version_required(tmp_path):
    def m(d):
        del d["components"]["nl6"]["version"]

    assert _path_of(tmp_path, m) == "components.nl6.version"


def test_numeric_version_rejected(tmp_path):
    def m(d):
        d["components"]["database"]["version"] = 18

    assert _path_of(tmp_path, m) == "components.database.version"


def test_non_mapping_top_level(tmp_path):
    p = tmp_path / "s.yml"
    p.write_text("- a\n- b\n")
    with pytest.raises(SpecError) as ei:
        load_spec(p)
    assert ei.value.path == ""


def test_post_deploy_resolves_against_spec_dir(tmp_path):
    spec = _load_modified(tmp_path, lambda d: d.update(post_deploy=["extra/x.yml"]))
    assert spec.post_deploy == [tmp_path / "extra" / "x.yml"]


def test_route_with_no_shared_network(tmp_path):
    def m(d):
        d["components"]["nl6"]["networks"] = ["es"]

    assert _path_of(tmp_path, m) == "components.core.routes[0].via"


def test_kinds():
    from olab.kinds import KINDS

    assert KINDS["nl6"].routed_cidr_default == "10.42.0.0/16"
    assert KINDS["opennms-core"].default_disk_gb == 40


def test_error_str_shows_path_and_message():
    e = SpecError("a.b", "boom")
    assert "a.b" in str(e)
    assert "boom" in str(e)


DISTRIBUTED = Path(__file__).parent / "fixtures" / "core-minion-kafka.yml"


def _load_distributed(tmp_path, mutate):
    import yaml

    data = yaml.safe_load(DISTRIBUTED.read_text())
    mutate(data)
    path = tmp_path / "spec.yml"
    path.write_text(yaml.safe_dump(data))
    return load_spec(path)


def _distributed_error(tmp_path, mutate):
    with pytest.raises(SpecError) as ei:
        _load_distributed(tmp_path, mutate)
    return ei.value


def test_segments_match_schema_enum():
    import json

    from olab.kinds import SEGMENTS

    schema = json.loads((Path(__file__).parent.parent / "olab/schema/spec-v2.json").read_text())
    assert schema["$defs"]["network"]["enum"] == list(SEGMENTS)


def test_segments_match_docs():
    import re

    from olab.kinds import SEGMENTS

    page = "website/docs/reference/lab-specs/networks.md"
    doc = (Path(__file__).parent.parent / page).read_text()
    section = doc.split("## Networks", 1)[1].split("\n## ", 1)[0]
    assert re.findall(r"^\| `([a-z]+)` \|", section, re.M) == list(SEGMENTS)


def test_unknown_segment(tmp_path):
    def m(d):
        d["components"]["nl6"]["networks"] = ["kafka"]

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == "components.nl6.networks[0]"
    assert "msgbus" in ei.value.message


def test_loads_distributed_lab():
    spec = load_spec(DISTRIBUTED)
    assert spec.networks == ["db", "msgbus", "sim"]
    assert spec.components["core"].peers == {
        "database": ("database", "db"),
        "broker": ("kafka", "msgbus"),
    }
    assert spec.components["minion"].peers == {"broker": ("kafka", "msgbus")}
    assert spec.components["kafka"].peers == {"clients": ("kafka", "msgbus")}
    assert spec.components["minion"].routes[0].via == "nl6"
    assert spec.components["core"].routes == []


def test_single_node_kind_rejects_count(tmp_path):
    def m(d):
        d["components"]["kafka"]["count"] = 3

    e = _distributed_error(tmp_path, m)
    assert e.path == "components.kafka.count"
    assert "one instance" in e.message


def test_minion_count_allowed(tmp_path):
    def m(d):
        d["components"]["minion"]["count"] = 2

    assert _load_distributed(tmp_path, m).components["minion"].count == 2


def test_core_without_database_fails_at_load(tmp_path):
    def m(d):
        del d["components"]["database"]

    e = _distributed_error(tmp_path, m)
    assert e.path == "components.core"
    assert "exactly one postgresql" in e.message


def test_database_with_count_rejected(tmp_path):
    def m(d):
        d["components"]["database"]["count"] = 2

    assert _path_of(tmp_path, m) == "components.database.count"


def test_minion_without_kafka(tmp_path):
    def m(d):
        del d["components"]["kafka"]

    e = _distributed_error(tmp_path, m)
    assert e.path == "components.minion"
    assert "exactly one kafka" in e.message


def test_two_brokers_rejected(tmp_path):
    def m(d):
        d["components"]["kafka2"] = dict(d["components"]["kafka"])

    assert _distributed_error(tmp_path, m).path == "components.core"


def test_two_metric_stores_rejected(tmp_path):
    def m(d):
        d["components"]["core"]["networks"].append("metrics")
        for name, kind in (("mimir", "mimir"), ("vm", "victoriametrics")):
            d["components"][name] = {
                "kind": kind,
                "version": "1",
                "resources": {"cpu": 2, "memory": "4Gi"},
                "networks": ["metrics"],
            }

    e = _distributed_error(tmp_path, m)
    assert e.path == "components.core"
    assert "at most one metric store" in e.message


def test_minion_and_core_on_different_brokers(tmp_path):
    def m(d):
        d["components"]["kafka2"] = {
            "kind": "kafka",
            "version": "4.4.0",
            "resources": {"cpu": 2, "memory": "4Gi"},
            "networks": ["es"],
        }
        d["components"]["minion"]["networks"] = ["es", "sim"]

    e = _distributed_error(tmp_path, m)
    assert e.path == "components.minion"
    assert "kafka2" in e.message and "core" in e.message


def test_core_without_kafka_but_minion_with(tmp_path):
    def m(d):
        d["components"]["core"]["networks"] = ["db"]

    e = _distributed_error(tmp_path, m)
    assert e.path == "components.minion"


def test_kafka_clients_on_different_segments(tmp_path):
    def m(d):
        d["components"]["kafka"]["networks"] = ["msgbus", "db"]
        d["components"]["core"]["networks"] = ["db"]

    e = _distributed_error(tmp_path, m)
    assert e.path == "components.minion"
    assert "one address" in e.message


def test_kafka_clients_share_one_of_several_segments(tmp_path):
    def m(d):
        d["components"]["kafka"]["networks"] = ["db", "msgbus"]

    spec = _load_distributed(tmp_path, m)
    # core shares db and msgbus with the broker, minion only msgbus: msgbus wins for all
    assert spec.components["core"].peers["broker"] == ("kafka", "msgbus")
    assert spec.components["minion"].peers["broker"] == ("kafka", "msgbus")
    assert spec.components["kafka"].peers["clients"] == ("kafka", "msgbus")


def test_kafka_without_clients_advertises_first_segment(tmp_path):
    def m(d):
        del d["components"]["minion"]
        d["components"]["core"]["networks"] = ["db"]

    spec = _load_distributed(tmp_path, m)
    assert spec.components["kafka"].peers == {"clients": ("kafka", "msgbus")}


def test_validate_reports_missing_kafka(tmp_path, capsys):
    import yaml

    from olab import cli

    data = yaml.safe_load(DISTRIBUTED.read_text())
    del data["components"]["kafka"]
    path = tmp_path / "spec.yml"
    path.write_text(yaml.safe_dump(data))
    assert cli.main(["validate", "-f", str(path)]) == 2
    assert "components.minion" in capsys.readouterr().err


def test_minion_listed_before_core(tmp_path):
    def m(d):
        comps = d["components"]
        d["components"] = {k: comps[k] for k in ["database", "kafka", "minion", "core", "nl6"]}

    spec = _load_distributed(tmp_path, m)
    assert spec.components["minion"].peers["broker"] == ("kafka", "msgbus")


def test_mimir_reached_over_two_segments_rejected(tmp_path):
    def m(d):
        d["components"]["core"]["networks"].append("metrics")
        d["components"]["core2"] = {
            "kind": "opennms-core",
            "version": "36.0.6",
            "resources": {"cpu": 4, "memory": "16Gi"},
            "networks": ["db", "msgbus", "es"],
        }
        d["components"]["mimir"] = {
            "kind": "mimir",
            "version": "3.0.4",
            "resources": {"cpu": 2, "memory": "4Gi"},
            "networks": ["metrics", "es"],
        }

    e = _distributed_error(tmp_path, m)
    assert e.path == "components.mimir"
    assert "one address" in e.message


def test_pg_hba_follows_core_database_peer(tmp_path):
    from olab.allocate import allocate
    from olab.config import load_config
    from olab.wiring import host_vars

    def m(d):
        # The core uses an external database but still shares db with the olab one.
        d["components"]["core"]["vars"] = {"opennms_datasource_db_host": "203.0.113.9"}

    spec = _load_distributed(tmp_path, m)
    cfg = load_config(Path(__file__).parent / "fixtures" / "config.example.yml").provider("kvm")
    hv = host_vars(spec, allocate(spec, cfg, tmp_path))
    assert hv["core-minion-kafka-database"]["postgres_hba_permissions_v4"] == "198.18.0.0/24"
    assert hv["core-minion-kafka-core"]["opennms_datasource_db_host"] == "203.0.113.9"


MON_FIXTURE = Path(__file__).parent / "fixtures" / "core-kafka-monitor.yml"


def _mon_path_of(tmp_path, mutate):
    data = yaml.safe_load(MON_FIXTURE.read_text())
    mutate(data)
    path = tmp_path / "spec.yml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(SpecError) as ei:
        load_spec(path)
    return ei.value


def _gw(d, outside=None):
    """Add a gateway component with the given outside block."""
    d["components"]["gw"] = {
        "kind": "gateway",
        "version": "1",
        "resources": {"cpu": 1, "memory": "1Gi"},
        "outside": outside if outside is not None else {"address": "dhcp"},
    }


def _mon_load(tmp_path, mutate):
    data = yaml.safe_load(MON_FIXTURE.read_text())
    mutate(data)
    path = tmp_path / "spec.yml"
    path.write_text(yaml.safe_dump(data))
    return load_spec(path)


def test_monitoring_fixture_loads():
    mon = load_spec(MON_FIXTURE).components["monitor"]
    assert mon.kind.name == "monitoring"
    assert mon.outside is None
    assert mon.profiling is True
    assert mon.peers["database"] == ("database", "db")
    assert mon.peers["broker"] == ("kafka", "msgbus")


def test_outside_fixed_address(tmp_path):
    def m(d):
        _gw(
            d,
            {
                "address": "203.0.113.50/24",
                "gateway": "203.0.113.1",
                "dns": ["203.0.113.1"],
            },
        )

    out = _mon_load(tmp_path, m).components["gw"].outside
    assert out.dhcp is False
    assert out.interface == IPv4Interface("203.0.113.50/24")
    assert out.gateway == IPv4Address("203.0.113.1")
    assert out.dns == [IPv4Address("203.0.113.1")]


def test_outside_fixed_needs_gateway(tmp_path):
    def m(d):
        _gw(d, {"address": "203.0.113.50/24"})

    assert _mon_path_of(tmp_path, m).path == "components.gw.outside.gateway"


def test_outside_fixed_needs_dns(tmp_path):
    def m(d):
        _gw(d, {"address": "203.0.113.50/24", "gateway": "203.0.113.1"})

    assert _mon_path_of(tmp_path, m).path == "components.gw.outside.dns"


def test_outside_dhcp_ignores_gateway_and_dns(tmp_path):
    def m(d):
        _gw(
            d,
            {
                "address": "dhcp",
                "gateway": "203.0.113.1",
                "dns": ["203.0.113.1"],
            },
        )

    out = _mon_load(tmp_path, m).components["gw"].outside
    assert out.dhcp is True and out.gateway is None and out.dns == []


def test_outside_gateway_outside_subnet(tmp_path):
    def m(d):
        _gw(
            d,
            {
                "address": "203.0.113.50/24",
                "gateway": "198.51.100.1",
            },
        )

    assert _mon_path_of(tmp_path, m).path == "components.gw.outside.gateway"


def test_outside_bad_address(tmp_path):
    def m(d):
        _gw(d, {"address": "nonsense"})

    assert _mon_path_of(tmp_path, m).path == "components.gw.outside.address"


def test_gateway_takes_outside(tmp_path):
    spec = _mon_load(tmp_path, _gw)
    gw = gateway_component(spec)
    assert gw is not None and gw.outside.dhcp
    assert monitoring_component(spec).outside is None


def test_gateway_requires_outside(tmp_path):
    def m(d):
        _gw(d)
        del d["components"]["gw"]["outside"]

    err = _mon_path_of(tmp_path, m)
    assert err.path == "components.gw.outside"
    assert err.message == "is required"


def test_outside_on_monitoring_names_the_move(tmp_path):
    def m(d):
        d["components"]["monitor"]["outside"] = {"address": "dhcp"}

    err = _mon_path_of(tmp_path, m)
    assert err.path == "components.monitor.outside"
    assert err.message == (
        "moved to a gateway component in olab 0.7.0; "
        "add a component of kind gateway and put outside there"
    )


def test_outside_on_other_kinds_is_refused(tmp_path):
    def m(d):
        d["components"]["database"]["outside"] = {"address": "dhcp"}

    err = _mon_path_of(tmp_path, m)
    assert err.path == "components.database.outside"
    assert err.message == "is only valid on a gateway component"


def test_gateway_has_no_internal_networks(tmp_path):
    def m(d):
        _gw(d)
        d["components"]["gw"]["networks"] = ["db"]

    err = _mon_path_of(tmp_path, m)
    assert err.path == "components.gw.networks"
    assert err.message == "a gateway sits on mgmt only"


def test_one_gateway_only(tmp_path):
    def m(d):
        _gw(d)
        d["components"]["gw2"] = dict(d["components"]["gw"])

    err = _mon_path_of(tmp_path, m)
    assert err.path == "components.gw2"
    assert err.message == "only one gateway component is allowed"


def test_monitoring_without_outside_is_valid(tmp_path):
    assert gateway_component(load_spec(MON_FIXTURE)) is None


def test_profiling_only_on_monitoring(tmp_path):
    def m(d):
        d["components"]["core"]["profiling"] = False

    assert _mon_path_of(tmp_path, m).path == "components.core.profiling"


def test_two_monitoring_components(tmp_path):
    def m(d):
        d["components"]["monitor2"] = dict(d["components"]["monitor"])

    err = _mon_path_of(tmp_path, m)
    assert err.path == "components.monitor2"
    assert "only one monitoring component" in err.message


def test_monitoring_needs_shared_kafka(tmp_path):
    def m(d):
        d["components"]["monitor"]["networks"] = ["db"]

    err = _mon_path_of(tmp_path, m)
    assert err.path == "components.monitor"
    assert "kafka" in err.message


def test_monitoring_needs_shared_postgresql(tmp_path):
    def m(d):
        d["components"]["monitor"]["networks"] = ["msgbus"]

    err = _mon_path_of(tmp_path, m)
    assert err.path == "components.monitor"
    assert "postgresql" in err.message


def test_monitoring_db_network_matches_core(tmp_path):
    def m(d):
        d["components"]["database"]["networks"] = ["db", "es"]
        d["components"]["monitor"]["networks"] = ["es", "msgbus"]

    err = _mon_path_of(tmp_path, m)
    assert err.path == "components.monitor"
    assert "must reach database on db like the core" in err.message


def test_lab_without_monitoring_unchanged():
    spec = load_spec(FIXTURE)
    assert all(c.outside is None for c in spec.components.values())
    assert monitoring_component(spec) is None


SENTINEL_BASE = Path(__file__).parent / "fixtures" / "core-kafka-monitor.yml"


def _sentinel_spec(tmp_path, mutate=None):
    """core-kafka-monitor with an Elasticsearch the Core reaches and a Sentinel next to it."""
    data = yaml.safe_load(SENTINEL_BASE.read_text())
    comps = data["components"]
    comps["es"] = {
        "kind": "elasticsearch",
        "version": "8.18.2",
        "resources": {"cpu": 2, "memory": "4Gi"},
        "networks": ["es"],
    }
    comps["core"]["networks"] = ["db", "msgbus", "es"]
    comps["sentinel"] = {
        "kind": "opennms-sentinel",
        "version": "36.0.6",
        "resources": {"cpu": 2, "memory": "4Gi"},
        "networks": ["db", "msgbus", "es"],
    }
    if mutate is not None:
        mutate(data)
    path = tmp_path / "sentinel.yml"
    path.write_text(yaml.safe_dump(data))
    return load_spec(path)


def _sentinel_error(tmp_path, mutate):
    with pytest.raises(SpecError) as ei:
        _sentinel_spec(tmp_path, mutate)
    return ei.value


def test_sentinel_peers(tmp_path):
    spec = _sentinel_spec(tmp_path)
    assert spec.components["sentinel"].peers == {
        "database": ("database", "db"),
        "broker": ("kafka", "msgbus"),
        "flows": ("es", "es"),
    }
    assert spec.components["kafka"].peers["clients"] == ("kafka", "msgbus")


def test_sentinel_without_elasticsearch(tmp_path):
    def m(d):
        del d["components"]["es"]

    e = _sentinel_error(tmp_path, m)
    assert e.path == "components.sentinel"
    assert "needs exactly one elasticsearch" in e.message


def test_sentinel_without_kafka(tmp_path):
    def m(d):
        d["components"]["sentinel"]["networks"] = ["db", "es"]

    e = _sentinel_error(tmp_path, m)
    assert e.path == "components.sentinel"
    assert "needs exactly one kafka" in e.message


def test_sentinel_without_postgresql(tmp_path):
    def m(d):
        d["components"]["sentinel"]["networks"] = ["msgbus", "es"]

    e = _sentinel_error(tmp_path, m)
    assert e.path == "components.sentinel"
    assert "needs exactly one postgresql component" in e.message


def test_sentinel_and_core_on_different_brokers(tmp_path):
    def m(d):
        d["components"]["kafka2"] = {
            "kind": "kafka",
            "version": "4.4.0",
            "resources": {"cpu": 2, "memory": "4Gi"},
            "networks": ["metrics"],
        }
        d["components"]["sentinel"]["networks"] = ["db", "metrics", "es"]

    e = _sentinel_error(tmp_path, m)
    assert e.path == "components.sentinel"
    assert "kafka2" in e.message and "core" in e.message


def test_sentinel_db_network_matches_core(tmp_path):
    def m(d):
        d["components"]["database"]["networks"] = ["db", "metrics"]
        d["components"]["sentinel"]["networks"] = ["metrics", "msgbus", "es"]

    e = _sentinel_error(tmp_path, m)
    assert e.path == "components.sentinel"
    assert "must reach database on db like the core core, not on metrics" in e.message


def test_core_must_reach_the_sentinel_elasticsearch(tmp_path):
    def m(d):
        d["components"]["core"]["networks"] = ["db", "msgbus"]

    e = _sentinel_error(tmp_path, m)
    assert e.path == "components.sentinel"
    assert e.message == (
        "persists flows to es but core does not reach it; put core on a network it shares with es"
    )


def test_sentinel_database_must_be_one_vm(tmp_path):
    # The core's own check on the database fires first; the sentinel's is the same rule.
    def m(d):
        d["components"]["database"]["count"] = 2

    e = _sentinel_error(tmp_path, m)
    assert e.path == "components.database.count"
    assert "must be 1" in e.message


def test_sentinel_needs_a_core(tmp_path):
    def m(d):
        del d["components"]["core"]
        del d["components"]["minion"]
        del d["components"]["monitor"]

    e = _sentinel_error(tmp_path, m)
    assert e.path == "components.sentinel"
    assert e.message == "needs an opennms-core in the spec; the core creates the database schema"


def test_sentinel_next_to_a_core_on_an_external_database(tmp_path):
    def m(d):
        d["components"]["core"]["vars"] = {"opennms_datasource_db_host": "192.0.2.5"}
        del d["components"]["monitor"]

    e = _sentinel_error(tmp_path, m)
    assert e.path == "components.sentinel"
    assert e.message == (
        "would use database but core sets opennms_datasource_db_host; "
        "set the same opennms_datasource_db_host in the vars of sentinel"
    )


def test_sentinel_with_its_own_database_host(tmp_path):
    def m(d):
        for name in ("core", "sentinel"):
            d["components"][name]["vars"] = {"opennms_datasource_db_host": "192.0.2.5"}
        del d["components"]["monitor"]
        del d["components"]["database"]
        d["components"]["core"]["networks"] = ["msgbus", "es"]
        d["components"]["sentinel"]["networks"] = ["msgbus", "es"]

    spec = _sentinel_spec(tmp_path, m)
    assert set(spec.components["sentinel"].peers) == {"broker", "flows"}


def test_spec_without_measurement_is_not_a_measurement():
    assert load_spec(FIXTURE).measurement is False


def test_measurement_true_is_read(tmp_path):
    def m(d):
        d["measurement"] = True

    assert _load_modified(tmp_path, m).measurement is True


def test_measurement_false_reads_like_an_absent_key(tmp_path):
    def m(d):
        d["measurement"] = False

    assert _load_modified(tmp_path, m).measurement is False


def test_measurement_must_be_a_boolean(tmp_path):
    def m(d):
        d["measurement"] = "yes"

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == "measurement"
    # Not "is not a known key": that is what an unpatched schema says for any new key.
    assert ei.value.message != "is not a known key"


def test_parse_spec_equals_load_spec():
    path = FIXTURE.parent / "compose-flows.yml"
    assert parse_spec(yaml.safe_load(path.read_text()), path.resolve().parent) == load_spec(path)
