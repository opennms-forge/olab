# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""The apps of the monitoring VM as kinds of their own on the compose provider."""

import json
from pathlib import Path

import pytest
import yaml

from olab import compose
from olab.allocate import allocate_compose
from olab.config import ProviderConfig
from olab.spec import SpecError, check_provider, load_spec
from tests.helpers import FakeRunner

FIXTURE = Path(__file__).parent / "fixtures" / "compose-apps.yml"
APPS = ("grafana", "prometheus", "pyroscope", "kafbat", "pgadmin")


def _lab(tmp_path, drop=()):
    """The fixture without the components `drop`, its allocation and its project."""
    data = yaml.safe_load(FIXTURE.read_text())
    for name in drop:
        del data["components"][name]
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "spec.yml"
    path.write_text(yaml.safe_dump(data))
    spec = load_spec(path)
    compose.check_spec(spec)
    cfg = ProviderConfig(name="compose", jump_host=None, mgmt=None)
    alloc = allocate_compose(spec, cfg, tmp_path / "state")
    doc, _ = compose.render_project(spec, alloc, dict.fromkeys(compose.secret_keys(spec), "x"))
    return spec, alloc, doc


def _addr(alloc, name: str, net: str) -> str:
    return str(next(n for n in alloc.nodes if n.component == name).internal[net])


def _env(doc, service: str) -> dict[str, str]:
    return doc["services"][service].get("environment", {})


def _file(doc, service: str, target: str) -> str:
    [source] = [c["source"] for c in doc["services"][service]["configs"] if c["target"] == target]
    return doc["configs"][source]["content"]


def test_grafana_reads_the_core_the_store_prometheus_and_pyroscope(tmp_path):
    _, alloc, doc = _lab(tmp_path)
    sources = yaml.safe_load(
        _file(doc, "grafana", "/etc/grafana/provisioning/datasources/olab.yml")
    )["datasources"]
    urls = {s["name"]: s["url"] for s in sources}
    assert urls == {
        "OpenNMS Performance": f"http://{_addr(alloc, 'core', 'metrics')}:8980/opennms",
        "OpenNMS Entity": f"http://{_addr(alloc, 'core', 'metrics')}:8980/opennms",
        "OpenNMS Flow": f"http://{_addr(alloc, 'core', 'metrics')}:8980/opennms",
        "Prometheus": f"http://{_addr(alloc, 'prometheus', 'metrics')}:9090",
        "Pyroscope": f"http://{_addr(alloc, 'pyroscope', 'metrics')}:4040",
        "VictoriaMetrics": f"http://{_addr(alloc, 'vm', 'metrics')}:8428/prometheus",
    }
    assert _env(doc, "grafana")["GF_INSTALL_PLUGINS"] == "opennms-opennms-app"
    assert _env(doc, "grafana")["GF_SECURITY_ADMIN_PASSWORD"] == "${GRAFANA_ADMIN_PASSWORD}"


def test_grafana_without_a_core_has_no_opennms_app(tmp_path):
    _, _, doc = _lab(tmp_path, drop=("minion", "core"))
    sources = _file(doc, "grafana", "/etc/grafana/provisioning/datasources/olab.yml")
    assert "OpenNMS" not in sources
    assert "GF_INSTALL_PLUGINS" not in _env(doc, "grafana")
    targets = [c["target"] for c in doc["services"]["grafana"]["configs"]]
    assert not [t for t in targets if "plugins" in t]


def test_prometheus_scrapes_the_jvms_it_reaches(tmp_path):
    _, alloc, doc = _lab(tmp_path)
    config = yaml.safe_load(_file(doc, "prometheus", "/etc/prometheus/prometheus.yml"))
    jobs = {j["job_name"]: j["static_configs"] for j in config["scrape_configs"]}
    assert [c["targets"] for c in jobs["jmx"]] == [
        [f"{_addr(alloc, 'core', 'metrics')}:9299"],
        [f"{_addr(alloc, 'minion', 'msgbus')}:9299"],
    ]
    assert [c["labels"]["app"] for c in jobs["jmx"]] == ["core", "minion"]
    assert set(jobs) == {"prometheus", "jmx", "victoriametrics", "pyroscope", "grafana"}
    for service in ("core", "minion"):
        assert _env(doc, service)["PROM_JMX_EXPORTER_ENABLED"] == "true"


def test_without_prometheus_no_jvm_exports_jmx(tmp_path):
    _, _, doc = _lab(tmp_path, drop=("prometheus",))
    for service in ("core", "minion"):
        assert "PROM_JMX_EXPORTER_ENABLED" not in _env(doc, service)


def test_the_core_profiles_itself_into_pyroscope(tmp_path):
    _, alloc, doc = _lab(tmp_path)
    env = _env(doc, "core")
    assert "-javaagent:/opt/opennms/agent/pyroscope-agent.jar" in env["JAVA_OPTS"].split()
    assert env["PYROSCOPE_SERVER_ADDRESS"] == f"http://{_addr(alloc, 'pyroscope', 'metrics')}:4040"
    assert env["PYROSCOPE_APPLICATION_NAME"] == "opennms-core"
    # The Minion image carries no Pyroscope agent.
    assert not [k for k in _env(doc, "minion") if k.startswith("PYROSCOPE")]


def test_without_pyroscope_the_core_starts_no_agent(tmp_path):
    _, _, doc = _lab(tmp_path, drop=("pyroscope",))
    assert "pyroscope" not in _env(doc, "core")["JAVA_OPTS"]


def test_kafbat_connects_to_kafka(tmp_path):
    _, alloc, doc = _lab(tmp_path)
    env = _env(doc, "kafbat")
    assert env["KAFKA_CLUSTERS_0_BOOTSTRAPSERVERS"] == f"{_addr(alloc, 'kafka', 'msgbus')}:9092"
    assert env["SERVER_PORT"] == "8081"
    assert doc["services"]["kafbat"]["depends_on"] == {"kafka": {"condition": "service_healthy"}}


def test_pgadmin_has_the_database_registered(tmp_path):
    _, alloc, doc = _lab(tmp_path)
    servers = json.loads(_file(doc, "pgadmin", "/etc/olab-pgadmin/servers.json"))["Servers"]
    assert servers["1"]["Host"] == _addr(alloc, "database", "db")
    assert servers["1"]["Port"] == 5432
    assert _env(doc, "pgadmin")["PGADMIN_DEFAULT_PASSWORD"] == "${PGADMIN_ADMIN_PASSWORD}"


@pytest.mark.parametrize(("app", "peer"), [("kafbat", "kafka"), ("pgadmin", "database")])
def test_an_app_without_its_peer_is_refused(tmp_path, app, peer):
    data = yaml.safe_load(FIXTURE.read_text())
    data["components"] = {k: v for k, v in data["components"].items() if k in (app, "vm")}
    data["components"][app]["networks"] = ["msgbus", "db"]
    path = tmp_path / "spec.yml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(SpecError) as e:
        load_spec(path)
    assert e.value.path == f"components.{app}"


def test_apps_with_a_login_get_a_password(tmp_path):
    spec, _, _ = _lab(tmp_path)
    assert compose.secret_keys(spec)[-2:] == ("grafana_admin_password", "pgadmin_admin_password")
    spec, _, _ = _lab(tmp_path / "less", drop=("grafana", "pgadmin"))
    assert compose.secret_keys(spec) == ("postgres_password", "opennms_datasource_db_password")


def test_deploy_creates_the_app_passwords(tmp_path):
    spec, alloc, _ = _lab(tmp_path)
    compose.deploy(FakeRunner(), spec, alloc, tmp_path / "dep", {})
    secrets = json.loads((tmp_path / "dep" / "secrets.json").read_text())
    assert {"grafana_admin_password", "pgadmin_admin_password"} <= set(secrets)


def test_endpoints_list_each_app_with_its_login(tmp_path):
    spec, alloc, _ = _lab(tmp_path)
    data = compose.endpoints(spec, alloc)["components"]
    host = compose.published(spec, alloc)
    assert {n: list(data[n]["urls"]) for n in APPS} == {
        "grafana": ["grafana"],
        "prometheus": ["prometheus"],
        "pyroscope": ["pyroscope"],
        "kafbat": ["kafka"],
        "pgadmin": ["pgadmin"],
    }
    assert data["grafana"]["urls"]["grafana"] == f"http://127.0.0.1:{host['grafana']['web']}/"
    assert data["grafana"]["logins"] == {"grafana": "admin"}
    assert data["pgadmin"]["logins"] == {"pgadmin": "admin@olab.lab"}


@pytest.mark.parametrize("provider", ["proxmox", "kvm", "vmware"])
def test_a_vm_provider_points_to_the_monitoring_kind(provider):
    spec = load_spec(FIXTURE)
    with pytest.raises(SpecError) as e:
        check_provider(spec, provider)
    assert e.value.path == "components.grafana.kind"
    assert e.value.message == (
        f"'grafana' is not available on the {provider} provider, "
        "use the monitoring kind, which runs it there"
    )
