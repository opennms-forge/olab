# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""`olab show <name>` renders a deployment from its endpoints file and allocation."""

from pathlib import Path

from olab import cli
from olab.allocate import allocate_compose
from olab.cli import _summary
from olab.config import ProviderConfig
from olab.spec import load_spec

BASE = {
    "deployment": "bench",
    "provider": "vmware",
    "jump_host": "jump.example.net",
    "measurement": False,
    "components": {},
}


def test_an_ordinary_lab_shows_no_measurement_line():
    assert "measurement" not in _summary(BASE)


def test_a_measurement_lab_says_so():
    out = _summary({**BASE, "measurement": True})
    assert "measurement: held still" in out


def test_a_measurement_lab_names_the_host_it_is_pinned_to():
    out = _summary({**BASE, "measurement": True, "measurement_host": "esx1.example.net"})
    assert "measurement: held still on esx1.example.net" in out


def test_an_endpoints_file_from_before_this_change_still_renders():
    older = {k: v for k, v in BASE.items() if k != "measurement"}
    assert "measurement" not in _summary(older)


def test_show_compose_lab(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OLAB_STATE_DIR", str(tmp_path))
    spec = load_spec(Path(__file__).parent / "fixtures" / "core-single.yml")
    allocate_compose(spec, ProviderConfig(name="compose", jump_host=None, mgmt=None), tmp_path)
    assert cli.main(["show"]) == 0
    out = capsys.readouterr().out
    assert "compose" in out
    assert "198.18.0.10" in out and "None" not in out
