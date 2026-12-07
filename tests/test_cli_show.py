# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""`olab show <name>` renders a deployment from its endpoints file and allocation."""

from olab.cli import _summary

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
