# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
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
    assert [p["hosts"] for p in _plays()] == ["all", "database", "core", "net_sim"]
    assert "olab_base" in _roles(_plays()[0])
