# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from olab.kinds import KINDS, VM_PROVIDERS

SITE = Path(__file__).parent.parent / "ansible" / "site.yml"


def _plays():
    return yaml.safe_load(SITE.read_text())


def _roles(play):
    return [r if isinstance(r, str) else r.get("role") for r in play.get("roles", [])]


@pytest.mark.parametrize(
    "kind",
    [k for k in KINDS.values() if k.providers & VM_PROVIDERS],
    ids=lambda k: k.name,
)
def test_every_kind_has_a_play(kind):
    """Each kind a VM provider runs: a compose-only kind has no group or role."""
    plays = [p for p in _plays() if p["hosts"] == kind.group]
    assert plays, f"no play targets {kind.group}"
    assert any(kind.role in _roles(p) for p in plays)


def test_play_order():
    assert [p["hosts"] for p in _plays()] == [
        "olab_nodes",
        "gateway",
        "monitored",
        "database",
        "message_broker",
        "elasticsearch",
        "mimir",
        "victoriametrics",
        "core",
        "sentinel",
        "minion",
        "net_sim",
        "monitoring",
    ]
    assert "olab_base" in _roles(_plays()[0])


def test_core_play_has_no_readiness_wait():
    # The pinned opennms_core role flushes its restart handler before its own readiness
    # wait (ansible-opennms 0.13.0, upstream #223), so olab carries no wait of its own (#87).
    core = next(p for p in _plays() if p["hosts"] == "core")
    assert "post_tasks" not in core


def test_opennms_collection_pin_carries_the_restart_fix():
    text = (Path(__file__).parent.parent / "ansible" / "requirements.yml").read_text()
    pin = re.search(r"ansible-opennms\.git\n.*\n\s+version: [0-9a-f]{40}  # v(\d+)\.(\d+)\.", text)
    assert pin, "indigo423.opennms is not pinned to a release commit SHA with a # vX.Y.Z comment"
    assert (int(pin.group(1)), int(pin.group(2))) >= (0, 13)


def test_opennms_collection_pin_lets_a_sentinel_persist_flows():
    # ansible-opennms 0.17.0 makes a Sentinel consume the flow queues and adds the switch that
    # stops the Core from consuming them too. 0.17.1 sets opennms.home, without which the
    # Sentinel's flow adapters fail at start while the play still ends green.
    text = (Path(__file__).parent.parent / "ansible" / "requirements.yml").read_text()
    pin = re.search(
        r"ansible-opennms\.git\n.*\n\s+version: [0-9a-f]{40}  # v(\d+)\.(\d+)\.(\d+)", text
    )
    assert pin, "indigo423.opennms is not pinned to a release commit SHA with a # vX.Y.Z comment"
    assert tuple(int(g) for g in pin.groups()) >= (0, 17, 1)


def test_ansible_cfg_resolves_roles_path(tmp_path):
    root = Path(__file__).parent.parent
    env = {**os.environ, "ANSIBLE_CONFIG": str(root / "ansible" / "ansible.cfg")}
    env.pop("ANSIBLE_ROLES_PATH", None)
    out = subprocess.run(
        [
            str(Path(sys.executable).parent / "ansible-config"),
            "dump",
            "--only-changed",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    roles = next(e["value"] for e in json.loads(out) if e["name"] == "DEFAULT_ROLES_PATH")
    assert (root / "ansible" / "roles").resolve() in [Path(p).resolve() for p in roles]


def test_every_collection_dependency_is_installed():
    """The install runs with --no-deps, so requirements.yml must pin every dependency itself."""
    root = Path(__file__).parent.parent / "build" / "collections" / "ansible_collections"
    manifests = sorted(root.glob("*/*/MANIFEST.json"))
    if not manifests:
        pytest.skip("run `make setup` to install the pinned collections")
    infos = [json.loads(m.read_text())["collection_info"] for m in manifests]
    installed = {f"{i['namespace']}.{i['name']}" for i in infos}
    missing = {
        f"{i['namespace']}.{i['name']} needs {dep}"
        for i in infos
        for dep in i.get("dependencies") or {}
        if dep not in installed
    }
    assert not missing


def test_kafka_play_downloads_with_retries():
    # archive.apache.org drops connections for minutes at a time (#186). The play fetches
    # kafka_url itself with retries, and the role extracts the cached file.
    kafka = next(p for p in _plays() if p["hosts"] == "message_broker")
    download = next(t for t in kafka["pre_tasks"] if "block" in t)
    # A broker that has Kafka extracted downloads nothing, so a re-run survives an outage.
    assert download["when"] == "not olab_kafka_extracted.stat.exists"
    fetch = next(t for t in download["block"] if "ansible.builtin.get_url" in t)
    assert fetch["ansible.builtin.get_url"]["url"] == "{{ kafka_url }}"
    assert fetch["retries"] >= 10 and fetch["until"].startswith("olab_kafka_fetch is succeeded or ")
    # A file left by an earlier run is fetched again, not reused.
    assert fetch["ansible.builtin.get_url"]["force"] is True
    pin = next(t for t in download["block"] if "ansible.builtin.set_fact" in t)
    assert pin["ansible.builtin.set_fact"]["kafka_url"] == fetch["ansible.builtin.get_url"]["dest"]
    cleanup = kafka["post_tasks"][0]["ansible.builtin.file"]
    assert cleanup == {"path": fetch["ansible.builtin.get_url"]["dest"], "state": "absent"}


def _docker_manager(root):
    """The file patterns and match string of the Renovate regex manager for Ansible images."""
    renovate = json.loads((root / "renovate.json").read_text())
    [manager] = [
        m
        for m in renovate["customManagers"]
        if m["datasourceTemplate"] == "docker" and "ansible" in m["managerFilePatterns"][0]
    ]
    [match] = manager["matchStrings"]
    # Renovate's named groups use the (?<name>...) syntax; Python spells it (?P<name>...).
    return [f.strip("/") for f in manager["managerFilePatterns"]], match.replace("(?<", "(?P<")


def test_traefik_is_pinned_once_and_tracked():
    # The gateway and the monitor run one Traefik image, and Renovate updates it (#188).
    root = Path(__file__).parent.parent
    image = re.compile(r"\btraefik(:v?\d|@sha256:)")
    pins = [
        p
        for d in ("ansible", "olab", "providers")
        for p in sorted((root / d).rglob("*"))
        if p.is_file()
        and ".terraform" not in p.parts
        and image.search(p.read_text(errors="ignore"))
    ]
    assert pins == [root / "ansible" / "group_vars" / "all.yml"]
    for role in ("olab_gateway", "olab_monitoring"):
        defaults = yaml.safe_load(
            (root / "ansible" / "roles" / role / "defaults" / "main.yml").read_text()
        )
        assert defaults[f"{role}_traefik_image"] == "{{ olab_traefik_image }}"
    files, pattern = _docker_manager(root)
    m = re.search(pattern, pins[0].read_text())
    assert m and m["depName"] == "docker.io/library/traefik" and m["currentValue"].startswith("v")
    assert any(re.fullmatch(f, "ansible/group_vars/all.yml") for f in files)


def test_monitoring_images_are_tracked():
    # Renovate updates every image the monitoring VM runs, by tag and digest (#198).
    root = Path(__file__).parent.parent
    path = "ansible/roles/olab_monitoring/defaults/main.yml"
    defaults = yaml.safe_load((root / path).read_text())
    images = {k: v for k, v in defaults.items() if k.endswith("_image") and not v.startswith("{{")}
    assert set(images) == {
        f"olab_monitoring_{n}_image"
        for n in ("prometheus", "pyroscope", "grafana", "pgadmin", "kafbat")
    }
    files, pattern = _docker_manager(root)
    assert any(re.fullmatch(f, path) for f in files)
    found = [
        f"{m['depName']}:{m['currentValue']}@{m['currentDigest']}"
        for m in re.finditer(pattern, (root / path).read_text())
    ]
    assert sorted(found) == sorted(images.values())
    # A commented-out pin is not a dependency.
    assert not re.search(pattern, "# olab_x_image: docker.io/a/b:1@sha256:" + "0" * 64)
