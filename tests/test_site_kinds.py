# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
import os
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


@pytest.mark.parametrize("kind", KINDS.values(), ids=lambda k: k.name)
def test_every_kind_has_a_play(kind):
    plays = [p for p in _plays() if p["hosts"] == kind.group]
    assert plays, f"no play targets {kind.group}"
    assert any(kind.role in _roles(p) for p in plays)


def test_play_order():
    assert [p["hosts"] for p in _plays()] == [
        "olab_nodes",
        "database",
        "message_broker",
        "elasticsearch",
        "mimir",
        "victoriametrics",
        "core",
        "minion",
        "net_sim",
    ]
    assert "olab_base" in _roles(_plays()[0])


def test_core_play_waits_for_the_web_ui_after_the_role_handlers():
    # post_tasks run after the handlers of the roles section have flushed (#71).
    core = next(p for p in _plays() if p["hosts"] == "core")
    tasks = core.get("post_tasks", [])
    assert [t["ansible.builtin.uri"]["url"] for t in tasks] == [
        "http://localhost:8980/opennms/login.jsp"
    ]
    # Like the role, skip the wait when Core is not started.
    assert "skip_startup" in tasks[0]["when"]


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
