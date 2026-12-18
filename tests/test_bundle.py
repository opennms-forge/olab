# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""A spec rendered as a directory of files that runs with plain Docker Compose."""

from ipaddress import IPv4Network
from pathlib import Path

import yaml

from olab.allocate import allocate_bundle
from olab.compose import _RECIPES, _Container, bundle_ports, render_bundle
from olab.kinds import KINDS
from olab.spec import parse_spec

FLOWS = Path(__file__).parent / "fixtures" / "compose-flows.yml"
SECRETS = {
    "postgres_password": "pw-postgres-1",
    "opennms_datasource_db_password": "pw-onms-db-2",
}


def _bundle(mutate=None):
    """The files of the flows lab without its simulator, and its parsed compose.yml."""
    data = yaml.safe_load(FLOWS.read_text())
    del data["components"]["nl6"]
    del data["components"]["minion"]["routes"]
    if mutate:
        mutate(data["components"])
    spec = parse_spec(data, FLOWS.parent)
    files = render_bundle(spec, allocate_bundle(spec, IPv4Network("198.19.0.0/16")), SECRETS)
    return files, yaml.safe_load(files["compose.yml"])


def _mounts(doc):
    """Each bind mount as (service, path in the bundle, path in the container)."""
    for name, service in doc["services"].items():
        for volume in service.get("volumes", []):
            source, target = volume.split(":")[:2]
            if source.startswith("./"):
                yield name, source[2:], target


def test_config_is_in_files_not_in_compose_yml():
    files, doc = _bundle()
    assert "configs" not in doc
    assert not any("configs" in s for s in doc["services"].values())
    top = {p.split("/")[0] for p in files}
    assert top == {"compose.yml", ".env", "core", "minion", "sentinel", "kafka"}
    assert "core/etc/opennms.properties.d/kafka.properties" in files
    assert "kafka/server.properties" in files


def test_config_directories_are_mounted():
    _, doc = _bundle()
    assert set(_mounts(doc)) == {
        ("core-init", "core/init.sh", "/init.sh"),
        ("core", "core/etc", "/opt/opennms-etc-overlay"),
        ("minion", "minion/etc", "/opt/minion-etc-overlay"),
        ("sentinel", "sentinel/etc", "/opt/sentinel-etc-overlay"),
        ("kafka", "kafka", "/mnt/shared/config"),
    }
    # Read-only, and labelled so that a host with SELinux lets the containers read them.
    assert "./core/etc:/opt/opennms-etc-overlay:ro,z" in doc["services"]["core"]["volumes"]


def test_every_mounted_path_is_in_the_bundle():
    files, doc = _bundle()
    for _, host, _ in _mounts(doc):
        assert any(p == host or p.startswith(f"{host}/") for p in files), host


def test_mimir_bundle_mounts_its_config():
    def mimir(components):
        components["metrics"].update(kind="mimir", version="3.2.7")

    files, doc = _bundle(mimir)
    assert "metrics/mimir.yaml" in files
    assert ("metrics", "metrics", "/etc/mimir") in set(_mounts(doc))
    assert yaml.safe_load(files["metrics/mimir.yaml"])["memberlist"]["advertise_addr"].startswith(
        "198.19."
    )


def test_mounted_files_hold_single_dollars():
    """Compose reads `$$` as `$` in compose.yml only, so a doubled one would break a script."""
    files, doc = _bundle()
    assert not [p for p, c in files.items() if "$$" in c and p != "compose.yml"]
    assert 'printf %s "$POSTGRES_PASSWORD"' in files["core/init.sh"]
    assert "hostKey = ${karaf.etc}/host.key\n" in files["sentinel/etc/org.apache.karaf.shell.cfg"]
    assert doc["services"]["core-init"]["entrypoint"] == ["/bin/bash", "/init.sh"]
    assert "command" not in doc["services"]["core-init"]


def test_published_ports():
    _, doc = _bundle()
    assert {n: s["ports"] for n, s in doc["services"].items() if "ports" in s} == {
        "core": ["127.0.0.1:8980:8980", "127.0.0.1:8101:8101"],
        "minion": ["127.0.0.1:8201:8201"],
        "sentinel": ["127.0.0.1:8301:8301"],
        "elasticsearch": ["127.0.0.1:9200:9200"],
    }


def test_bundle_ports_names_them():
    assert {k: p for k in KINDS if (p := bundle_ports(k))} == {
        "opennms-core": {"web UI": 8980, "Karaf shell": 8101},
        "opennms-minion": {"Karaf shell": 8201},
        "opennms-sentinel": {"Karaf shell": 8301},
        "elasticsearch": {"API": 9200},
        "nl6": {"API": 8080},
        "grafana": {"web UI": 3000},
        "prometheus": {"web UI": 9090},
        "pyroscope": {"web UI": 4040},
        "kafbat": {"web UI": 8081},
        "pgadmin": {"web UI": 5050},
    }


def test_no_two_kinds_publish_one_port():
    """A bundle publishes each port on the same host port, so a stack can hold every kind."""
    ports = [p for k in KINDS for p in bundle_ports(k).values()]
    assert len(ports) == len(set(ports))


def test_sentinel_shell_listens_outside_its_container():
    files, _ = _bundle()
    assert "sshHost = 0.0.0.0\n" in files["sentinel/etc/org.apache.karaf.shell.cfg"]


def test_metrics_are_kept_for_30_days():
    _, doc = _bundle()
    command = doc["services"]["metrics"]["command"]
    assert command == ["-storageDataPath=/storage", "-retentionPeriod=30d"]


def test_only_the_retention_differs_from_a_lab():
    """A flag the lab's VictoriaMetrics gains later reaches the bundle too."""
    lab = _Container(fields={"command": ["-retentionPeriod=1d", "-later"]})
    bundle = _RECIPES["victoriametrics"].bundle(lab)
    assert bundle.fields["command"] == ["-retentionPeriod=30d", "-later"]


def test_project_has_the_name_of_the_spec():
    assert _bundle()[1]["name"] == "compose-flows"


def test_passwords_are_in_dotenv_only():
    files, _ = _bundle()
    for value in SECRETS.values():
        assert [p for p, c in files.items() if value in c] == [".env"]
    assert files[".env"] == (
        "POSTGRES_PASSWORD='pw-postgres-1'\nOPENNMS_DATASOURCE_DB_PASSWORD='pw-onms-db-2'\n"
    )


def test_compose_yml_has_no_yaml_aliases():
    assert "&id" not in _bundle()[0]["compose.yml"]
