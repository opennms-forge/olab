# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""The stack editor's choices, and the bundle they become."""

import io
import itertools
import json
import re
import tarfile
from pathlib import Path

import pytest
import yaml

from olab.compose import check_spec
from olab.editor import archive, form, preview, spec_file, stack_spec
from olab.spec import SpecError, load_spec

ROOT = Path(__file__).parent.parent
BASE = {"provider": "compose", "name": "opennms", "store": "victoriametrics"}
STORES = ("rrd", "victoriametrics", "mimir")
OPTIONS = ("minion", "elasticsearch", "sentinel", "nl6")
APPS = ("grafana", "prometheus", "pyroscope", "kafbat", "pgadmin")
COMBOS = [
    (store, picked)
    for store in STORES
    for n in range(len(OPTIONS) + 1)
    for picked in itertools.combinations(OPTIONS, n)
] + [(store, OPTIONS + APPS) for store in STORES]


@pytest.mark.parametrize(("store", "picked"), COMBOS)
def test_every_combination_builds(store, picked):
    spec = stack_spec({**BASE, "store": store, "components": list(picked)})
    check_spec(spec)
    want = {"core", "postgresql", *picked}
    if store != "rrd":
        want.add(store)
    if {"minion", "sentinel", "kafbat"} & set(picked):
        want.add("kafka")
    if "sentinel" in picked:
        want.add("elasticsearch")
    assert set(spec.components) == want
    # A Core without a store writes RRD files.
    assert spec.components["core"].peers.get("timeseries", ("rrd",))[0] == store


def test_rrd_is_the_default_and_adds_nothing():
    rows = {c["id"]: c for c in form()["components"]}
    assert next(i for i, c in rows.items() if c["group"] == "store") == "rrd"
    assert (rows["rrd"]["cpu"], rows["rrd"]["memory"], rows["rrd"]["ports"]) == (0, 0, [])
    choices = {**BASE, "store": "rrd"}
    assert set(stack_spec(choices).components) == {"core", "postgresql"}
    with _open(archive(choices)) as tar:
        assert not [n for n in tar.getnames() if "timeseries" in n or "prometheus" in n]


@pytest.mark.parametrize(("store", "picked"), COMBOS)
def test_every_download_is_complete(store, picked):
    """Every path compose.yml mounts is in the archive, and only .env holds a password."""
    with _open(archive({**BASE, "store": store, "components": list(picked)})) as tar:
        files = {m.name: tar.extractfile(m).read().decode() for m in tar if m.isfile()}
        names = set(tar.getnames())
    services = yaml.safe_load(files["opennms/compose.yml"])["services"].values()
    mounts = {v.split(":")[0] for s in services for v in s.get("volumes", []) if v[:2] == "./"}
    assert "./core/etc" in mounts
    assert {f"opennms/{m[2:]}" for m in mounts} <= names
    passwords = re.findall(r"='(.+)'", files["opennms/.env"])
    # The database's two, and the admin password of Grafana and of pgAdmin.
    assert len(passwords) == 2 + len({"grafana", "pgadmin"} & set(picked))
    for password in passwords:
        assert [n for n, text in files.items() if password in text] == ["opennms/.env"]


@pytest.mark.parametrize(("store", "picked"), COMBOS)
def test_every_spec_file_is_the_stack(store, picked, tmp_path):
    """`olab up` reads the same components, sizes and networks that the bundle has."""
    choices = {
        **BASE,
        "store": store,
        "components": list(picked),
        "sizes": {"core": {"cpu": 3, "memory": 6}},
    }
    path = tmp_path / "opennms.yml"
    path.write_text(spec_file(choices))
    spec, want = load_spec(path), stack_spec(choices)
    check_spec(spec)
    assert (spec.name, spec.components) == (want.name, want.components)


@pytest.mark.parametrize("name", ["no", "null", "y"])
def test_spec_file_keeps_a_name_that_yaml_could_read_as_something_else(name, tmp_path):
    path = tmp_path / "stack.yml"
    path.write_text(spec_file({**BASE, "name": name}))
    assert load_spec(path).name == name


def test_spec_file_says_how_to_run_it():
    assert "olab up -f opennms.yml --provider compose" in spec_file(BASE).splitlines()[0]


def test_sizes_start_at_the_minimum_and_can_grow():
    spec = stack_spec({**BASE, "sizes": {"core": {"memory": 6}}})
    core, database = spec.components["core"].size, spec.components["postgresql"].size
    assert (core.vcpu, core.memory_mib) == (2, 6144)
    assert (database.vcpu, database.memory_mib) == (1, 1024)


def test_size_of_an_unpicked_component_is_ignored():
    """The page keeps the size of a component after it is unticked."""
    spec = stack_spec({**BASE, "sizes": {"minion": {"cpu": 0}}})
    assert "minion" not in spec.components


@pytest.mark.parametrize(
    ("change", "path"),
    [
        ({"name": "../x"}, "name"),
        ({"name": "Core"}, "name"),
        ({"name": "a" * 21}, "name"),
        ({"name": ""}, "name"),
        ({"name": "opennms\n"}, "name"),
        ({"name": "olab-lab"}, "name"),
        ({"name": 7}, "name"),
        ({"provider": "kvm"}, "provider"),
        ({"store": "prometheus"}, "store"),
        ({"store": ["mimir", "victoriametrics"]}, "store"),
        ({"components": ["kafka"]}, "components"),
        ({"components": [["minion"]]}, "components"),
        ({"components": "minion"}, "components"),
        ({"sizes": []}, "sizes"),
        ({"sizes": {"core": 4}}, "sizes.core"),
        ({"sizes": {"core": {"memory": 3}}}, "sizes.core.memory"),
        ({"sizes": {"core": {"memory": 4.5}}}, "sizes.core.memory"),
        ({"sizes": {"core": {"memory": ""}}}, "sizes.core.memory"),
        ({"sizes": {"core": {"memory": "6"}}}, "sizes.core.memory"),
        ({"sizes": {"core": {"memory": 100000}}}, "sizes.core.memory"),
        ({"sizes": {"core": {"cpu": True}}}, "sizes.core.cpu"),
    ],
)
def test_refuses(change, path):
    with pytest.raises(SpecError) as e:
        stack_spec({**BASE, **change})
    assert e.value.path == path


@pytest.mark.parametrize("missing", ["provider", "name", "store"])
def test_refuses_a_missing_choice(missing):
    with pytest.raises(SpecError) as e:
        stack_spec({k: v for k, v in BASE.items() if k != missing})
    assert e.value.path == missing


def _open(data: bytes) -> tarfile.TarFile:
    return tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")


def _dotenv(data: bytes) -> str:
    with _open(data) as tar:
        return tar.extractfile("opennms/.env").read().decode()


def test_archive():
    with _open(archive(BASE)) as tar:
        members = {m.name: m for m in tar}
        compose = tar.extractfile("opennms/compose.yml").read().decode()
    assert all(n == "opennms" or n.startswith("opennms/") for n in members)
    assert "opennms/core/etc/opennms.properties.d/timeseries.properties" in members
    assert members["opennms/.env"].mode == 0o600
    assert {m.mode for n, m in members.items() if m.isfile() and n != "opennms/.env"} == {0o644}
    assert {m.mode for m in members.values() if m.isdir()} == {0o755}
    assert compose == preview(BASE)


def test_archive_lists_each_directory_before_its_files():
    """An extractor creates a missing parent with the umask, which may shut the containers out."""
    with _open(archive({**BASE, "components": ["sentinel"]})) as tar:
        seen = set()
        for member in tar:
            parent = member.name.rpartition("/")[0]
            assert not parent or parent in seen, member.name
            seen.add(member.name)


def test_each_archive_has_its_own_passwords():
    assert _dotenv(archive(BASE)) != _dotenv(archive(BASE))


def test_form():
    data = form()
    assert json.loads(json.dumps(data)) == data
    assert data["providers"] == ["compose"]
    assert data["name"] == "my-stack"
    rows = {c["id"]: c for c in data["components"]}
    assert {i: (c["cpu"], c["memory"]) for i, c in rows.items()} == {
        "core": (2, 4),
        "postgresql": (1, 1),
        "rrd": (0, 0),
        "victoriametrics": (1, 1),
        "mimir": (1, 1),
        "minion": (1, 1),
        "elasticsearch": (1, 2),
        "sentinel": (1, 1),
        "nl6": (1, 1),
        "grafana": (1, 1),
        "prometheus": (1, 1),
        "pyroscope": (1, 1),
        "kafbat": (1, 1),
        "pgadmin": (1, 1),
        "kafka": (1, 1),
    }
    # Exact, so a release always builds the same stack. Renovate moves the numbers.
    # RRDtool is part of the Core image, so it has no version of its own.
    assert rows["rrd"]["version"] == ""
    for row in (r for i, r in rows.items() if i != "rrd"):
        assert re.fullmatch(r"\d+\.\d+(\.\d+)?", row["version"]), row["id"]
    assert rows["postgresql"]["version"].startswith("18.")
    assert list(rows) == [
        "core",
        "postgresql",
        "rrd",
        "victoriametrics",
        "mimir",
        "minion",
        "elasticsearch",
        "sentinel",
        "nl6",
        "grafana",
        "prometheus",
        "pyroscope",
        "kafbat",
        "pgadmin",
        "kafka",
    ]
    assert {i: c["group"] for i, c in rows.items()} == {
        "core": "base",
        "postgresql": "base",
        "rrd": "store",
        "victoriametrics": "store",
        "mimir": "store",
        "minion": "option",
        "elasticsearch": "option",
        "sentinel": "option",
        "nl6": "tooling",
        "grafana": "tooling",
        "prometheus": "tooling",
        "pyroscope": "tooling",
        "kafbat": "tooling",
        "pgadmin": "tooling",
        "kafka": "added",
    }
    assert {i: c["needs"] for i, c in rows.items() if c["needs"]} == {
        "minion": ["kafka"],
        "sentinel": ["kafka", "elasticsearch"],
        "kafbat": ["kafka"],
    }
    assert [(p["label"], p["port"]) for c in rows.values() for p in c["ports"]] == [
        ("Core web UI", 8980),
        ("Core Karaf shell", 8101),
        ("Minion Karaf shell", 8201),
        ("Elasticsearch API", 9200),
        ("Sentinel Karaf shell", 8301),
        ("nl6 API", 8080),
        ("Grafana web UI", 3000),
        ("Prometheus web UI", 9090),
        ("Pyroscope web UI", 4040),
        ("Kafbat web UI", 8081),
        ("pgAdmin web UI", 5050),
    ]


def test_nl6_runs_the_release_of_the_collection_pin():
    """As in the catalog: the collection pin is the nl6 release olab was tested with."""
    text = (ROOT / "ansible" / "requirements.yml").read_text()
    pin = re.search(r"labmonkeys-space/nl6\.git.*\n.*\n\s+version: [0-9a-f]{40}  # v(\S+)", text)
    rows = {c["id"]: c for c in form()["components"]}
    assert rows["nl6"]["version"] == pin.group(1)


def test_core_reaches_the_devices_nl6_simulates():
    spec = stack_spec({**BASE, "components": ["nl6", "minion"]})
    assert [r.via for r in spec.components["core"].routes] == ["nl6"]
    assert "sim" in spec.components["core"].networks
    assert not spec.components["minion"].routes
    assert not stack_spec(BASE).components["core"].routes


def test_no_image_is_latest():
    doc = yaml.safe_load(preview({**BASE, "components": list(OPTIONS)}))
    images = [s["image"] for s in doc["services"].values()]
    # The Core and its init, the route helper and one image each for the rest.
    assert len(images) == 10
    assert not [i for i in images if i.endswith(":latest")]


def test_renovate_reads_every_version():
    renovate = json.loads((ROOT / "renovate.json").read_text())
    [manager] = [m for m in renovate["customManagers"] if "editor" in m["managerFilePatterns"][0]]
    assert re.search(manager["managerFilePatterns"][0].strip("/"), "olab/editor.py")
    [match] = manager["matchStrings"]
    source = (ROOT / "olab" / "editor.py").read_text()
    # Renovate's named groups use the (?<name>...) syntax; Python spells it (?P<name>...).
    found = {
        m["depName"]: m["currentValue"] for m in re.finditer(match.replace("(?<", "(?P<"), source)
    }
    rows = {c["id"]: c["version"] for c in form()["components"]}
    assert found == {
        "opennms/horizon": rows["core"],
        "postgres": rows["postgresql"],
        "victoriametrics/victoria-metrics": rows["victoriametrics"],
        "grafana/mimir": rows["mimir"],
        "apache/kafka": rows["kafka"],
        "docker.elastic.co/elasticsearch/elasticsearch": rows["elasticsearch"],
        "grafana/grafana": rows["grafana"],
        "quay.io/prometheus/prometheus": rows["prometheus"],
        "grafana/pyroscope": rows["pyroscope"],
        "ghcr.io/kafbat/kafka-ui": rows["kafbat"],
        "dpage/pgadmin4": rows["pgadmin"],
    }
    version = manager["extractVersionTemplate"].replace("(?<", "(?P<")
    assert re.search(version, "v1.158.0")["version"] == "1.158.0"
    assert re.search(version, "18.7")["version"] == "18.7"
    for tag in ("latest", "38.0.0-SNAPSHOT", "r425-862a4e17", "4.4.0-rc4", "18.7-alpine", "18"):
        assert not re.search(version, tag), tag


@pytest.mark.parametrize("name", ["Core", "", "a" * 21, "opennms\n", 7, None])
def test_a_bad_name_says_what_a_name_is(name):
    with pytest.raises(SpecError) as e:
        stack_spec({**BASE, "name": name})
    assert e.value.message == (
        "use 1 to 20 lowercase letters, digits and dashes, starting with a letter"
    )


def test_each_part_names_the_providers_that_run_it():
    """The page shows a part only for those. RRDtool runs where the Core does."""
    rows = {c["id"]: c for c in form()["components"]}
    every = ["compose", "kvm", "proxmox", "vmware"]
    apps = {"grafana", "prometheus", "pyroscope", "kafbat", "pgadmin"}
    assert {i: c["providers"] for i, c in rows.items()} == {
        i: ["compose"] if i in apps else every for i in rows
    }
    assert all(form()["providers"][0] in c["providers"] for c in rows.values())
