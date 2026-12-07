# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from pathlib import Path

import yaml

from olab.allocate import allocate
from olab.config import load_config
from olab.monitoring import agent_vars, grafana_datasources, prometheus_config, traefik_dynamic
from olab.spec import load_spec
from olab.wiring import host_vars

MONITORING = Path(__file__).parent / "fixtures" / "core-kafka-monitor.yml"
EXAMPLE = Path(__file__).parent / "fixtures" / "config.example.yml"
PREFIX = "core-kafka-monitor"


def _setup(tmp_path, mutate=None):
    path = MONITORING
    if mutate:
        data = yaml.safe_load(MONITORING.read_text())
        mutate(data)
        path = tmp_path / "spec.yml"
        path.write_text(yaml.safe_dump(data))
    spec = load_spec(path)
    cfg = load_config(EXAMPLE).provider("proxmox")
    return spec, allocate(spec, cfg, tmp_path / "state")


def _job(cfg, name):
    return next(j for j in cfg["scrape_configs"] if j["job_name"] == name)


def test_node_job_lists_every_vm_by_mgmt(tmp_path):
    spec, alloc = _setup(tmp_path)
    cfg = prometheus_config(spec, alloc)
    assert cfg["global"]["scrape_interval"] == "15s"
    node = _job(cfg, "node")
    assert len(node["static_configs"]) == 6
    got = {sc["labels"]["instance"]: sc["targets"] for sc in node["static_configs"]}
    assert got == {n.hostname: [f"{n.mgmt}:9100"] for n in alloc.nodes}
    assert got[f"{PREFIX}-core"] == ["192.0.2.102:9100"]


def test_self_jobs(tmp_path):
    spec, alloc = _setup(tmp_path)
    cfg = prometheus_config(spec, alloc)
    prom = _job(cfg, "prometheus")
    assert prom["metrics_path"] == "/prometheus/metrics"
    assert prom["static_configs"][0]["targets"] == ["localhost:9090"]
    assert _job(cfg, "pyroscope")["static_configs"][0]["targets"] == ["localhost:4040"]
    names = [j["job_name"] for j in cfg["scrape_configs"]]
    assert "victoriametrics" not in names and "mimir" not in names


def test_store_job(tmp_path):
    def add_vm(data):
        comps = data["components"]
        comps["vm"] = {
            "kind": "victoriametrics",
            "version": "1",
            "resources": {"cpu": 2, "memory": "4Gi"},
        }
        comps["vm"]["networks"] = ["metrics"]
        comps["core"]["networks"].append("metrics")

    spec, alloc = _setup(tmp_path, add_vm)
    job = _job(prometheus_config(spec, alloc), "victoriametrics")
    vm = next(n for n in alloc.nodes if n.component == "vm")
    assert job["static_configs"] == [
        {"targets": [f"{vm.mgmt}:8428"], "labels": {"instance": vm.hostname}}
    ]
    uids = [d.get("uid") for d in grafana_datasources(spec, alloc)]
    assert "victoriametrics" in uids


def test_jmx_job_targets_core_and_minion(tmp_path):
    spec, alloc = _setup(tmp_path)
    job = _job(prometheus_config(spec, alloc), "jmx")
    nodes = {n.component: n for n in alloc.nodes}
    assert job["static_configs"] == [
        {
            "targets": [f"{nodes[c].mgmt}:9299"],
            "labels": {"app": app, "instance": nodes[c].hostname},
        }
        for c, app in (("core", "core"), ("minion", "minion"))
    ]


def test_agent_vars_enable_jmx(tmp_path):
    spec, alloc = _setup(tmp_path)
    assert (
        agent_vars(spec, alloc, spec.components["core"])["opennms_core_jmx_exporter_port"] == 9299
    )
    assert (
        agent_vars(spec, alloc, spec.components["minion"])["opennms_minion_jmx_exporter_port"]
        == 9299
    )
    assert "opennms_jvm_conf" in agent_vars(spec, alloc, spec.components["core"])
    assert agent_vars(spec, alloc, spec.components["kafka"]) == {}


def test_traefik_routes_present(tmp_path):
    spec, alloc = _setup(tmp_path)
    http = traefik_dynamic(spec, alloc)["http"]
    assert set(http["routers"]) == {
        "grafana",
        "prometheus",
        "pyroscope",
        "opennms",
        "kafka",
        "pgadmin",
        "opensim",
        "opensim-assets",
    }
    svc = http["services"]
    assert svc["opennms"]["loadBalancer"]["servers"][0]["url"] == "https://192.0.2.102:8443"
    assert svc["opensim"]["loadBalancer"]["servers"][0]["url"] == "http://192.0.2.104:8080"
    assert svc["grafana"]["loadBalancer"]["servers"][0]["url"] == "http://host.docker.internal:3000"
    assert set(http["middlewares"]) == {"pyroscope-strip", "opensim-strip"}
    for name, r in http["routers"].items():
        assert r["service"] in svc, name


def test_traefik_without_kafka(tmp_path):
    def drop(data):
        comps = data["components"]
        for name in ("kafka", "minion", "nl6"):
            del comps[name]
        comps["core"]["networks"] = ["db"]
        comps["monitor"]["networks"] = ["db"]

    spec, alloc = _setup(tmp_path, drop)
    http = traefik_dynamic(spec, alloc)["http"]
    assert "kafka" not in http["routers"] and "kafka" not in http["services"]
    assert "opensim" not in http["routers"] and "opensim-strip" not in http["middlewares"]
    assert "pgadmin" in http["routers"]


def test_datasources_uids(tmp_path):
    spec, alloc = _setup(tmp_path)
    ds = grafana_datasources(spec, alloc)
    by_name = {d["name"]: d for d in ds}
    assert "pyroscope" in [d.get("uid") for d in ds]
    assert by_name["Pyroscope"]["url"] == "http://localhost:4040"
    assert by_name["Prometheus"]["url"] == "http://localhost:9090/prometheus"
    pg = by_name["PostgreSQL"]
    assert pg["url"] == "198.18.0.10:5432"
    assert pg["secureJsonData"]["password"] == "{{ opennms_datasource_db_password }}"
    for name in ("OpenNMS Performance", "OpenNMS Entity", "OpenNMS Flow"):
        assert by_name[name]["url"] == "https://192.0.2.102:8443/opennms"
        # The Core's certificate is self-signed.
        assert by_name[name]["jsonData"] == {"tlsSkipVerify": True}
    assert "Elasticsearch" not in by_name


def test_agent_vars_profiling_on(tmp_path):
    spec, alloc = _setup(tmp_path)
    addr = "http://192.0.2.105:4040"
    assert agent_vars(spec, alloc, spec.components["core"]) == {
        "opennms_core_jmx_exporter_port": 9299,
        "opennms_jvm_conf": {
            "PYROSCOPE_AGENT_ENABLED": 1,
            "PYROSCOPE_APPLICATION_NAME": "opennms-core",
            "PYROSCOPE_SERVER_ADDRESS": addr,
        },
    }
    assert agent_vars(spec, alloc, spec.components["minion"]) == {
        "opennms_minion_jmx_exporter_port": 9299,
        "opennms_minion_pyroscope": {
            "PYROSCOPE_APPLICATION_NAME": "opennms-minion",
            "PYROSCOPE_SERVER_ADDRESS": addr,
        },
    }
    assert agent_vars(spec, alloc, spec.components["kafka"]) == {}
    hv = host_vars(spec, alloc)
    assert hv[f"{PREFIX}-core"]["opennms_jvm_conf"]["PYROSCOPE_SERVER_ADDRESS"] == addr


def test_agent_vars_profiling_off(tmp_path):
    spec, alloc = _setup(tmp_path, lambda d: d["components"]["monitor"].update(profiling=False))
    assert agent_vars(spec, alloc, spec.components["core"]) == {
        "opennms_core_jmx_exporter_port": 9299
    }
    assert agent_vars(spec, alloc, spec.components["minion"]) == {
        "opennms_minion_jmx_exporter_port": 9299
    }
    hv = host_vars(spec, alloc)
    assert "opennms_jvm_conf" not in hv[f"{PREFIX}-core"]
    assert "opennms_minion_pyroscope" not in hv[f"{PREFIX}-minion"]


def test_spec_vars_override_agent_vars(tmp_path):
    def heap(data):
        data["components"]["core"]["vars"] = {"opennms_jvm_conf": {"JAVA_HEAP_SIZE": 4096}}

    spec, alloc = _setup(tmp_path, heap)
    conf = host_vars(spec, alloc)[f"{PREFIX}-core"]["opennms_jvm_conf"]
    assert conf["JAVA_HEAP_SIZE"] == 4096
    assert conf["PYROSCOPE_AGENT_ENABLED"] == 1


def test_monitoring_host_vars(tmp_path):
    spec, alloc = _setup(tmp_path)
    v = host_vars(spec, alloc)[f"{PREFIX}-monitor"]
    assert v["olab_monitoring_kafka"] == "198.18.1.11:9092"
    assert v["olab_monitoring_postgres"] == {"host": "198.18.0.10", "port": 5432}
    assert v["olab_monitoring_cn"] == f"{PREFIX}-monitor"
    assert v["olab_monitoring_prometheus"] == prometheus_config(spec, alloc)
    assert v["olab_monitoring_traefik"] == traefik_dynamic(spec, alloc)
    assert v["olab_monitoring_datasources"] == grafana_datasources(spec, alloc)


def test_monitoring_vars_have_no_outside_nic(tmp_path):
    spec, alloc = _setup(tmp_path)
    assert "olab_monitoring_outside_nic" not in host_vars(spec, alloc)[f"{PREFIX}-monitor"]


def test_monitor_traefik_routes_are_pinned(tmp_path):
    spec, alloc = _setup(tmp_path)
    http = traefik_dynamic(spec, alloc)["http"]
    assert list(http["routers"]) == [
        "grafana", "prometheus", "pyroscope", "opennms", "kafka", "pgadmin", "opensim",
        "opensim-assets",
    ]  # fmt: skip
    assert http["routers"]["opensim"]["middlewares"] == ["opensim-strip"]
    assert http["routers"]["opensim-assets"]["rule"] == (
        "PathPrefix(`/web`) || PathPrefix(`/api`) || Path(`/logo.png`)"
    )
    assert http["middlewares"] == {
        "pyroscope-strip": {"stripPrefix": {"prefixes": ["/pyroscope"]}},
        "opensim-strip": {"stripPrefix": {"prefixes": ["/nl6"]}},
    }
    assert http["services"]["opennms"] == {
        "loadBalancer": {
            "servers": [{"url": "https://192.0.2.102:8443"}],
            "serversTransport": "opennms",
        }
    }
    assert http["serversTransports"] == {"opennms": {"insecureSkipVerify": True}}
    assert http["services"]["opensim"] == {
        "loadBalancer": {"servers": [{"url": "http://192.0.2.104:8080"}]}
    }
    assert http["services"]["kafka"] == {
        "loadBalancer": {"servers": [{"url": "http://host.docker.internal:8080"}]}
    }


def test_monitoring_host_vars_without_peers(tmp_path):
    def bare(data):
        comps = data["components"]
        data["components"] = {"nl6": comps["nl6"], "monitor": comps["monitor"]}
        data["components"]["monitor"]["networks"] = ["sim"]

    spec, alloc = _setup(tmp_path, bare)
    v = host_vars(spec, alloc)[f"{PREFIX}-monitor"]
    assert v["olab_monitoring_kafka"] is None
    assert v["olab_monitoring_postgres"] is None
    names = [d["name"] for d in v["olab_monitoring_datasources"]]
    assert names == ["Prometheus", "Pyroscope"]
    assert "opennms" not in v["olab_monitoring_traefik"]["http"]["routers"]


def _add_sentinel(data):
    comps = data["components"]
    comps["es"] = {
        "kind": "elasticsearch",
        "version": "8.18.2",
        "resources": {"cpu": 2, "memory": "4Gi"},
        "networks": ["es"],
    }
    comps["core"]["networks"].append("es")
    comps["sentinel"] = {
        "kind": "opennms-sentinel",
        "version": "36.0.6",
        "resources": {"cpu": 2, "memory": "4Gi"},
        "networks": ["db", "msgbus", "es"],
    }


def test_sentinel_agent_vars(tmp_path):
    spec, alloc = _setup(tmp_path, _add_sentinel)
    mon = next(n for n in alloc.nodes if n.component == "monitor")
    assert agent_vars(spec, alloc, spec.components["sentinel"]) == {
        "opennms_sentinel_jmx_exporter_port": 9299,
        # No PYROSCOPE_AGENT_ENABLED: the Sentinel's agent reads it as a boolean and `1` is false.
        "opennms_sentinel_pyroscope": {
            "PYROSCOPE_APPLICATION_NAME": "opennms-sentinel",
            "PYROSCOPE_SERVER_ADDRESS": f"http://{mon.mgmt}:4040",
        },
    }


def test_jmx_job_targets_the_sentinel(tmp_path):
    spec, alloc = _setup(tmp_path, _add_sentinel)
    node = next(n for n in alloc.nodes if n.component == "sentinel")
    job = _job(prometheus_config(spec, alloc), "jmx")
    assert {
        "targets": [f"{node.mgmt}:9299"],
        "labels": {"app": "sentinel", "instance": node.hostname},
    } in job["static_configs"]


def test_sentinel_without_monitoring_has_no_agent_vars(tmp_path):
    def m(data):
        _add_sentinel(data)
        del data["components"]["monitor"]

    spec, alloc = _setup(tmp_path, m)
    assert agent_vars(spec, alloc, spec.components["sentinel"]) == {}


def test_sentinel_profiling_off(tmp_path):
    def m(data):
        _add_sentinel(data)
        data["components"]["monitor"]["profiling"] = False

    spec, alloc = _setup(tmp_path, m)
    assert agent_vars(spec, alloc, spec.components["sentinel"]) == {
        "opennms_sentinel_jmx_exporter_port": 9299
    }
