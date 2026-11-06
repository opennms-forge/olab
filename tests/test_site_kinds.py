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

from olab.kinds import KINDS

SITE = Path(__file__).parent.parent / "ansible" / "site.yml"


def _plays():
    return yaml.safe_load(SITE.read_text())


def _roles(play):
    return [r if isinstance(r, str) else r.get("role") for r in play.get("roles", [])]


@pytest.mark.parametrize(
    "kind",
    list(KINDS.values()),
    ids=lambda k: k.name,
)
def test_every_kind_has_a_play(kind):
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
