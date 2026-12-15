# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path

import pytest

from olab.allocate import allocate
from olab.config import load_config
from olab.spec import load_spec
from olab.wiring import host_vars, nic_name, routes

FIXTURE = Path(__file__).parent / "fixtures" / "core-single.yml"
DISTRIBUTED = Path(__file__).parent / "fixtures" / "core-minion-kafka.yml"
EXAMPLE = Path(__file__).parent / "fixtures" / "config.example.yml"


def _setup(tmp_path, provider="proxmox", mutate=None, fixture=FIXTURE):
    spec = load_spec(fixture)
    if mutate:
        mutate(spec)
    cfg = load_config(EXAMPLE).provider(provider)
    return spec, allocate(spec, cfg, tmp_path), cfg


def test_core_db_host(tmp_path):
    v = host_vars(*_setup(tmp_path)[:2])["core-single-core"]
    assert v["opennms_datasource_db_host"] == "198.18.0.10"
    assert v["opennms_version"] == "37.0.0"


def test_pg_hba(tmp_path):
    v = host_vars(*_setup(tmp_path)[:2])["core-single-database"]
    assert v["postgres_listen_addresses"] == "*"
    assert v["postgres_hba_permissions_v4"] == "198.18.0.0/24"
    assert v["pg_version"] == "18"


def test_nl6_interface(tmp_path):
    v = host_vars(*_setup(tmp_path)[:2])["core-single-nl6"]
    assert v["nl6_net_interface"] == "ens19"
    assert v["nl6_version"] == "0.41.0"


def test_nl6_interface_kvm(tmp_path):
    v = host_vars(*_setup(tmp_path, "kvm")[:2])["core-single-nl6"]
    assert v["nl6_net_interface"] == "enp2s0"


def test_nic_name():
    assert nic_name("proxmox", 0) == "ens18"
    assert nic_name("proxmox", 2) == "ens20"
    assert nic_name("kvm", 0) == "enp1s0"
    assert nic_name("kvm", 2) == "enp3s0"


def test_core_route(tmp_path):
    assert routes(*_setup(tmp_path)[:2])["core-single-core"] == [("10.42.0.0/16", "198.18.1.12")]


def test_route_honors_sim_network_override(tmp_path):
    def m(s):
        s.components["nl6"].vars["nl6_sim_network"] = "10.42.8.0/24"

    r = routes(*_setup(tmp_path, mutate=m)[:2])
    assert r["core-single-core"] == [("10.42.8.0/24", "198.18.1.12")]


def test_spec_vars_win(tmp_path):
    def m(s):
        s.components["core"].vars["opennms_datasource_db_host"] = "203.0.113.9"

    v = host_vars(*_setup(tmp_path, mutate=m)[:2])["core-single-core"]
    assert v["opennms_datasource_db_host"] == "203.0.113.9"


def _distributed(tmp_path, provider="proxmox", mutate=None):
    spec, alloc, _ = _setup(tmp_path, provider, mutate, DISTRIBUTED)
    return spec, alloc, host_vars(spec, alloc)


# Allocation order: database .10, kafka .11, core .12, minion .13, nl6 .14.
# db=198.18.0, msgbus=198.18.1, sim=198.18.2.
KAFKA_MSGBUS = "198.18.1.11"


def test_kafka_advertises_client_segment(tmp_path):
    v = _distributed(tmp_path)[2]["core-minion-kafka-kafka"]
    props = v["kafka_server_properties"]
    assert props["advertised.listeners"] == f"PLAINTEXT://{KAFKA_MSGBUS}:9092"
    assert props["listeners"] == "PLAINTEXT://:9092,CONTROLLER://:9093"
    assert props["log.dirs"] == "{{ kafka_log_dir }}"
    assert v["kafka_version"] == "4.4.0"


def test_core_with_kafka(tmp_path):
    v = _distributed(tmp_path)[2]["core-minion-kafka-core"]
    assert v["opennms_datasource_db_host"] == "198.18.0.10"
    assert v["opennms_message_broker"] == "kafka"
    broker = v["opennms_properties_message_broker"]
    assert broker["org.opennms.core.ipc.kafka.bootstrap.servers"] == f"{KAFKA_MSGBUS}:9092"
    assert broker["org.opennms.core.ipc.strategy"] == "kafka"
    assert "opennms_elastic_flows" not in v
    assert "opennms_remotewrite" not in v


def test_core_without_kafka_keeps_default(tmp_path):
    v = host_vars(*_setup(tmp_path)[:2])["core-single-core"]
    assert "opennms_message_broker" not in v
    assert "opennms_properties_message_broker" not in v


def test_minion_vars(tmp_path):
    v = _distributed(tmp_path)[2]["core-minion-kafka-minion"]
    assert v["opennms_version"] == "37.0.0"
    assert v["opennms_minion_kafka"] == {"bootstrap.servers": f"{KAFKA_MSGBUS}:9092"}
    assert v["opennms_minion_controller"] == {
        "id": "core-minion-kafka-minion",
        "location": "minion",
    }


def test_minion_location_override_keeps_id(tmp_path):
    def m(s):
        s.components["minion"].vars["opennms_minion_controller"] = {"location": "remote"}

    v = _distributed(tmp_path, mutate=m)[2]["core-minion-kafka-minion"]
    assert v["opennms_minion_controller"] == {
        "id": "core-minion-kafka-minion",
        "location": "remote",
    }


def test_scalar_var_replaces(tmp_path):
    def m(s):
        s.components["minion"].vars["opennms_version"] = "36.0.4"

    v = _distributed(tmp_path, mutate=m)[2]["core-minion-kafka-minion"]
    assert v["opennms_version"] == "36.0.4"


def test_minion_routes_to_nl6_and_core_does_not(tmp_path):
    spec, alloc, _ = _distributed(tmp_path)
    r = routes(spec, alloc)
    assert r["core-minion-kafka-minion"] == [("10.42.0.0/16", "198.18.2.14")]
    assert r["core-minion-kafka-core"] == []


def test_nl6_interface_follows_minion_route(tmp_path):
    assert (
        _distributed(tmp_path / "pve")[2]["core-minion-kafka-nl6"]["nl6_net_interface"] == "ens19"
    )
    kvm = _distributed(tmp_path / "kvm", "kvm")[2]["core-minion-kafka-nl6"]
    assert kvm["nl6_net_interface"] == "enp2s0"


def _with_store(kind):
    def m(s):
        from olab.kinds import KINDS
        from olab.spec import Component, _resolve_peers

        s.components["core"].networks.append("metrics")
        s.components["store"] = Component("store", KINDS[kind], "1", s.components["kafka"].size)
        s.components["store"].networks = ["metrics"]
        s.networks.append("metrics")
        for c in s.components.values():
            c.peers.clear()
        _resolve_peers(s.components)

    return m


def test_core_with_victoriametrics(tmp_path):
    hv = _distributed(tmp_path, mutate=_with_store("victoriametrics"))[2]
    # store is allocated after nl6: host .15 on metrics 198.18.3
    assert hv["core-minion-kafka-core"]["opennms_remotewrite"] == {
        "enabled": True,
        "write_url": "http://198.18.3.15:8428/api/v1/write",
        "read_url": "http://198.18.3.15:8428/prometheus/api/v1",
    }
    assert "mimir_instance_addr" not in hv["core-minion-kafka-store"]


def test_core_with_mimir(tmp_path):
    hv = _distributed(tmp_path, mutate=_with_store("mimir"))[2]
    assert hv["core-minion-kafka-core"]["opennms_remotewrite"] == {
        "enabled": True,
        "write_url": "http://198.18.3.15:8080/api/v1/push",
        "read_url": "http://198.18.3.15:8080/prometheus/api/v1",
    }
    assert hv["core-minion-kafka-store"]["mimir_instance_addr"] == "198.18.3.15"
    assert hv["core-minion-kafka-store"]["mimir_version"] == "1"


def test_core_with_elasticsearch(tmp_path):
    def m(s):
        from olab.kinds import KINDS
        from olab.spec import Component, _resolve_peers

        s.components["core"].networks.append("es")
        s.components["es"] = Component(
            "es", KINDS["elasticsearch"], "8.18.2", s.components["kafka"].size
        )
        s.components["es"].networks = ["es"]
        s.networks.append("es")
        for c in s.components.values():
            c.peers.clear()
        _resolve_peers(s.components)

    hv = _distributed(tmp_path, mutate=m)[2]
    assert hv["core-minion-kafka-core"]["opennms_elastic_flows"] == {
        "elasticUrl": "http://198.18.3.15:9200"
    }
    assert hv["core-minion-kafka-es"]["es_version"] == "8.18.2"


def test_kafka_properties_match_the_pinned_role_defaults():
    """The dict is written in full, so it must not drift from the stub_kafka defaults."""
    import yaml

    from olab.wiring import KAFKA_SERVER_PROPERTIES

    collection = Path(__file__).parent.parent / "build/collections/ansible_collections"
    defaults = collection / "indigo423/opennms/roles/stub_kafka/defaults/main.yml"
    if not defaults.exists():
        pytest.skip("run `make setup` to install the pinned collection")
    role = yaml.safe_load(defaults.read_text())["kafka_server_properties"]
    assert KAFKA_SERVER_PROPERTIES == role


def test_remotewrite_version_matches_the_pinned_role_default():
    """The Compose Core downloads the remote write plugin the opennms_core role installs."""
    import yaml

    from olab.compose import _REMOTEWRITE_VERSION

    collection = Path(__file__).parent.parent / "build/collections/ansible_collections"
    defaults = collection / "indigo423/opennms/roles/opennms_core/defaults/main.yml"
    if not defaults.exists():
        pytest.skip("run `make setup` to install the pinned collection")
    role = yaml.safe_load(defaults.read_text())["opennms_remotewrite_version"]
    assert _REMOTEWRITE_VERSION == str(role), "bump _REMOTEWRITE_SHA256 with the version"


def test_nic_name_vmware():
    assert [nic_name("vmware", i) for i in range(4)] == ["ens160", "ens192", "ens224", "ens256"]


def test_nl6_interface_vmware(tmp_path):
    v = host_vars(*_setup(tmp_path, "vmware")[:2])["core-single-nl6"]
    assert v["nl6_net_interface"] == "ens192"


def test_core_single_host_vars_unchanged(tmp_path):
    # The golden inventory pins the host vars of a lab without a monitoring component.
    golden = json.loads((FIXTURE.parent / "core-single.inventory.json").read_text())
    want = {
        h: {k: v for k, v in hv.items() if not k.startswith("ansible_")}
        for h, hv in golden["all"]["hosts"].items()
    }
    assert host_vars(*_setup(tmp_path)[:2]) == want


GATEWAY = Path(__file__).parent / "fixtures" / "core-kafka-gateway.yml"
MONITOR = Path(__file__).parent / "fixtures" / "core-kafka-monitor.yml"


@pytest.mark.parametrize("fixture", [GATEWAY, MONITOR], ids=["gateway", "monitor"])
def test_core_keeps_the_collection_web_defaults_behind_traefik(tmp_path, fixture):
    # ansible-opennms v0.16.0 serves HTTPS with an https:// base URL by default, and rejects
    # opennms.web.base-url in opennms_properties_webapp.
    spec, alloc, _ = _setup(tmp_path, fixture=fixture)
    v = host_vars(spec, alloc)[f"{spec.name}-core"]
    assert "opennms_properties_webapp" not in v
    assert not any(k.startswith("opennms_web_") for k in v)


def test_core_web_spec_vars_pass_through(tmp_path):
    def m(s):
        s.components["core"].vars["opennms_web_base_url"] = "https://lab.example.net%c/"

    v = host_vars(*_setup(tmp_path, fixture=GATEWAY, mutate=m)[:2])["core-kafka-gateway-core"]
    assert v["opennms_web_base_url"] == "https://lab.example.net%c/"


def _sentinel(tmp_path, mutate=None):
    """core-minion-kafka with an Elasticsearch the Core reaches and a Sentinel next to it."""
    import yaml

    data = yaml.safe_load(DISTRIBUTED.read_text())
    comps = data["components"]
    comps["core"]["networks"] = ["db", "msgbus", "es"]
    comps["es"] = {
        "kind": "elasticsearch",
        "version": "8.18.2",
        "resources": {"cpu": 2, "memory": "4Gi"},
        "networks": ["es"],
    }
    comps["sentinel"] = {
        "kind": "opennms-sentinel",
        "version": "36.0.6",
        "resources": {"cpu": 2, "memory": "4Gi"},
        "networks": ["db", "msgbus", "es"],
    }
    if mutate is not None:
        mutate(data)
    path = tmp_path / "core-minion-kafka.yml"
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    spec = load_spec(path)
    alloc = allocate(spec, load_config(EXAMPLE).provider("proxmox"), tmp_path)
    return spec, alloc, host_vars(spec, alloc)


# The Elasticsearch is .15. The Core lists es before the Minion lists sim, so es is 198.18.2.
ES_URL = "http://198.18.2.15:9200"


def test_sentinel_vars(tmp_path):
    v = _sentinel(tmp_path)[2]["core-minion-kafka-sentinel"]
    assert v == {
        "opennms_version": "36.0.6",
        "opennms_datasource_db_host": "198.18.0.10",
        "opennms_sentinel_kafka": {
            "bootstrap.servers": f"{KAFKA_MSGBUS}:9092",
            "group.id": "OpenNMS",
        },
        "opennms_elastic_flows": {"elasticUrl": ES_URL},
        "opennms_sentinel_controller": {
            "id": "core-minion-kafka-sentinel",
            "location": "sentinel",
        },
    }


def test_core_next_to_a_sentinel_stops_its_flow_adapters(tmp_path):
    v = _sentinel(tmp_path)[2]["core-minion-kafka-core"]
    assert v["opennms_core_flow_adapters_enabled"] is False
    assert v["opennms_elastic_flows"] == {"elasticUrl": ES_URL}


def test_core_without_a_sentinel_keeps_its_flow_adapters(tmp_path):
    def m(d):
        del d["components"]["sentinel"]

    v = _sentinel(tmp_path, m)[2]["core-minion-kafka-core"]
    assert v["opennms_elastic_flows"] == {"elasticUrl": ES_URL}
    assert "opennms_core_flow_adapters_enabled" not in v


def test_two_sentinels_share_the_group(tmp_path):
    def m(d):
        d["components"]["sentinel"]["count"] = 2

    spec, alloc, hv = _sentinel(tmp_path, m)
    hosts = [n.hostname for n in alloc.nodes if n.component == "sentinel"]
    assert len(hosts) == 2
    assert [hv[h]["opennms_sentinel_controller"]["id"] for h in hosts] == hosts
    assert {hv[h]["opennms_sentinel_kafka"]["group.id"] for h in hosts} == {"OpenNMS"}


def test_core_flow_adapter_override_wins(tmp_path):
    def m(d):
        d["components"]["core"]["vars"] = {"opennms_core_flow_adapters_enabled": True}

    v = _sentinel(tmp_path, m)[2]["core-minion-kafka-core"]
    assert v["opennms_core_flow_adapters_enabled"] is True


def test_sentinel_elastic_flows_spec_vars_are_merged(tmp_path):
    def m(d):
        d["components"]["sentinel"]["vars"] = {
            "opennms_elastic_flows": {"elasticIndexStrategy": "daily"}
        }

    v = _sentinel(tmp_path, m)[2]["core-minion-kafka-sentinel"]
    assert v["opennms_elastic_flows"] == {"elasticUrl": ES_URL, "elasticIndexStrategy": "daily"}


def test_sentinel_with_its_own_database_host_keeps_it(tmp_path):
    def m(d):
        for name in ("core", "sentinel"):
            d["components"][name]["vars"] = {"opennms_datasource_db_host": "192.0.2.5"}

    v = _sentinel(tmp_path, m)[2]["core-minion-kafka-sentinel"]
    assert v["opennms_datasource_db_host"] == "192.0.2.5"


def test_catalog_flow_lab_leaves_flow_persistence_to_the_sentinel(tmp_path):
    catalog = Path(__file__).parent.parent / "catalog" / "core-sentinel-flows.yml"
    spec, alloc, _ = _setup(tmp_path, fixture=catalog)
    hv = host_vars(spec, alloc)
    core, sentinel = hv["core-sentinel-flows-core"], hv["core-sentinel-flows-sentinel"]
    assert core["opennms_core_flow_adapters_enabled"] is False
    assert core["opennms_elastic_flows"] == sentinel["opennms_elastic_flows"]
