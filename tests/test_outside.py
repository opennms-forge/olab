# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from types import SimpleNamespace

import pytest

from olab import outside
from olab.allocate import Network, Node
from olab.kinds import KINDS
from olab.outside import (
    OutsideAddressError,
    domifaddr_addresses,
    outside_address,
    pick_outside_address,
)
from olab.run import RunError
from olab.sizes import Size
from olab.spec import Component, Outside, load_spec
from olab.tofu import _mac
from tests.helpers import FIXTURE, FakeRunner

MGMT = IPv4Network("192.0.2.0/24")
INTERNAL = IPv4Network("10.42.0.0/24")
LAB_INTERNAL = IPv4Network("198.18.0.0/16")
ISOLATED_MGMT = IPv4Network("198.18.0.0/24")
HOST = "lab-gw"


class SeqRunner(FakeRunner):
    """Returns the next scripted text for each captured call."""

    def __init__(self, outputs):
        super().__init__()
        self.outputs = list(outputs)
        self.quiet = []

    def run(self, argv, env=None, cwd=None, *, quiet=False, capture=False):
        super().run(argv, env, cwd, quiet=quiet, capture=capture)
        self.quiet.append(quiet or capture)
        if self.outputs and isinstance(self.outputs[0], Exception):
            raise self.outputs.pop(0)
        return self.outputs.pop(0) if capture and self.outputs else ("" if capture else None)


def _setup(provider="proxmox", address="dhcp", mgmt=MGMT):
    spec = load_spec(FIXTURE)
    comp = Component(
        "gw",
        KINDS["gateway"],
        "1",
        Size(memory_mib=1024, vcpu=1, disk_gb=None),
        outside=Outside(address),
    )
    spec.components["gw"] = comp
    node = Node("gw", HOST, comp.name, 0, IPv4Address("198.18.0.1"))
    networks = {"mgmt": Network("mgmt", ISOLATED_MGMT), "i": Network("i", INTERNAL)}
    alloc = SimpleNamespace(deployment="lab", nodes=[node], networks=networks)
    pcfg = SimpleNamespace(
        name=provider,
        mgmt=SimpleNamespace(cidr=mgmt),
        internal_cidr=LAB_INTERNAL,
        jump_host="olab@jump",
    )
    cfg = SimpleNamespace(ssh_private_key=Path("/k/id"))
    return spec, alloc, pcfg, cfg


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(outside, "_sleep", lambda s: None)


def test_pick_skips_mgmt_and_internal():
    got = pick_outside_address(
        ["127.0.0.1", "192.0.2.101", "10.42.0.5", "203.0.113.77"], [MGMT, INTERNAL]
    )
    assert got == IPv4Address("203.0.113.77")


def test_pick_skips_loopback_and_ipv6():
    assert pick_outside_address(["::1", "fe80::1", "169.254.1.1", "127.0.0.1", "x"], []) is None
    assert pick_outside_address(["2001:db8::1", "198.51.100.9"], []) == IPv4Address("198.51.100.9")


def test_pick_none_when_only_excluded():
    assert pick_outside_address(["192.0.2.5", "10.42.0.9"], [MGMT, INTERNAL]) is None


def test_fixed_address_needs_no_runner_call():
    spec, alloc, pcfg, cfg = _setup(address="198.51.100.20/24")
    r = FakeRunner()
    assert outside_address(r, cfg, pcfg, spec, alloc, Path("/t"), {}) == IPv4Address(
        "198.51.100.20"
    )
    assert r.calls == []


def test_no_gateway_returns_none():
    spec, alloc, pcfg, cfg = _setup()
    spec.components = {}
    r = FakeRunner()
    assert outside_address(r, cfg, pcfg, spec, alloc, Path("/t"), {}) is None
    assert r.calls == []


def test_dhcp_proxmox_retries_then_returns():
    spec, alloc, pcfg, cfg = _setup()
    good = json.dumps(
        {
            "gw": {
                "lo": ["127.0.0.1"],
                "docker0": ["198.19.0.1"],
                "ens18": ["198.18.0.1"],
                "ens19": ["203.0.113.77"],
            }
        }
    )
    r = SeqRunner(["{}", good])
    assert outside_address(r, cfg, pcfg, spec, alloc, Path("/t"), {}) == IPv4Address("203.0.113.77")
    argvs = [a for a, _, _ in r.calls]
    assert [a[2:4] for a in argvs] == [
        ["output", "-json"],
        ["apply", "-refresh-only"],
        ["output", "-json"],
    ]
    assert argvs[0][-1] == "guest_addresses"
    assert sum("-refresh-only" in a for a in argvs) == 1
    assert all(r.quiet)


def test_dhcp_proxmox_ignores_other_nics():
    spec, alloc, pcfg, cfg = _setup()
    only_docker = json.dumps({"gw": {"docker0": ["198.19.0.1"], "ens19": []}})
    with pytest.raises(OutsideAddressError):
        outside_address(SeqRunner([only_docker] * 200), cfg, pcfg, spec, alloc, Path("/t"), {})


def test_dhcp_vmware_uses_default_address():
    spec, alloc, pcfg, cfg = _setup("vmware")
    r = SeqRunner([json.dumps({"gw": None}), json.dumps({"gw": "203.0.113.78"})])
    got = outside_address(r, cfg, pcfg, spec, alloc, Path("/t"), {})
    assert got == IPv4Address("203.0.113.78")
    assert r.calls[0][0][-1] == "default_address"


def _kvm_table(outside_name="enp2s0", outside_mac=None):
    mac = outside_mac or _mac("lab", "gw", 1)
    return (
        " Name       MAC address          Protocol     Address\n"
        "-------------------------------------------------------\n"
        " docker0    02:42:ac:11:00:01    ipv4         198.19.0.1/16\n"
        " lo         00:00:00:00:00:00    ipv4         127.0.0.1/8\n"
        " -          -                    ipv6         ::1/128\n"
        " enp1s0     52:54:00:aa:bb:01    ipv4         198.18.0.1/24\n"
        " enp3s0     52:54:00:aa:bb:03    ipv4         198.51.100.33/24\n"
        f" {outside_name:<10} {mac}    ipv6         fe80::1/64\n"
        " -          -                    ipv4         203.0.113.77/24\n"
    )


def test_dhcp_kvm_parses_domifaddr():
    spec, alloc, pcfg, cfg = _setup("kvm")
    r = SeqRunner([_kvm_table()])
    got = outside_address(r, cfg, pcfg, spec, alloc, Path("/t"), {})
    assert got == IPv4Address("203.0.113.77")
    argv = r.calls[0][0]
    assert argv[0] == "ssh"
    assert argv[-6:] == ["olab@jump", "virsh", "domifaddr", HOST, "--source", "agent"]


def test_domifaddr_matches_by_mac_when_renamed():
    mac = _mac("lab", "gw", 1)
    table = _kvm_table(outside_name="eth9")
    assert domifaddr_addresses(table, "enp2s0", mac) == ["203.0.113.77"]
    assert domifaddr_addresses(table, "enp9s0", "52:54:00:00:00:00") == []


def test_dhcp_gives_up(monkeypatch):
    monkeypatch.setattr("olab.outside.SSH_ATTEMPTS", 3)
    spec, alloc, pcfg, cfg = _setup()
    with pytest.raises(
        OutsideAddressError, match=f"{HOST} got no outside address on ens19 after 3 attempts"
    ):
        outside_address(SeqRunner([]), cfg, pcfg, spec, alloc, Path("/t"), {})


def test_dhcp_error_names_candidates_and_last_error(monkeypatch):
    monkeypatch.setattr("olab.outside.SSH_ATTEMPTS", 2)
    spec, alloc, pcfg, cfg = _setup()
    seen = json.dumps({"gw": {"ens19": ["169.254.3.4"]}})
    err = RunError(["tofu"], 1, output="Warning: x\nError: agent not running")
    r = SeqRunner([err, seen])
    with pytest.raises(OutsideAddressError) as e:
        outside_address(r, cfg, pcfg, spec, alloc, Path("/t"), {})
    assert "last seen: 169.254.3.4" in str(e.value)
    assert "last error: Error: agent not running" in str(e.value)


def test_dhcp_prints_one_line_per_attempt(monkeypatch, capsys):
    monkeypatch.setattr("olab.outside.SSH_ATTEMPTS", 2)
    spec, alloc, pcfg, cfg = _setup()
    with pytest.raises(OutsideAddressError):
        outside_address(SeqRunner([]), cfg, pcfg, spec, alloc, Path("/t"), {})
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        f"waiting for the outside address of {HOST} (1/2)",
        f"waiting for the outside address of {HOST} (2/2)",
    ]


def test_dhcp_kvm_retries_after_run_error():
    spec, alloc, pcfg, cfg = _setup("kvm")
    table = " enp2s0  52:54:00:aa:bb:03  ipv4  203.0.113.77/24\n"
    r = SeqRunner([RunError(["ssh"], 1), table])
    got = outside_address(r, cfg, pcfg, spec, alloc, Path("/t"), {})
    assert got == IPv4Address("203.0.113.77")
    assert len(r.calls) == 2


def test_dhcp_all_run_errors_give_up(monkeypatch):
    monkeypatch.setattr("olab.outside.SSH_ATTEMPTS", 2)
    spec, alloc, pcfg, cfg = _setup("kvm")
    r = SeqRunner([RunError(["ssh"], 1), RunError(["ssh"], 1)])
    with pytest.raises(
        OutsideAddressError, match=f"{HOST} got no outside address on enp2s0 after 2"
    ):
        outside_address(r, cfg, pcfg, spec, alloc, Path("/t"), {})


def test_outside_dhcp_lease_in_provider_mgmt_cidr_is_accepted():
    spec, alloc, pcfg, cfg = _setup(mgmt=IPv4Network("198.51.100.0/24"))
    r = SeqRunner([json.dumps({"gw": {"ens19": ["198.51.100.67"]}})])
    got = outside_address(r, cfg, pcfg, spec, alloc, Path("/t"), {})
    assert got == IPv4Address("198.51.100.67")


def test_outside_dhcp_skips_isolated_mgmt_and_internal():
    spec, alloc, pcfg, cfg = _setup()
    seen = json.dumps({"gw": {"ens19": ["198.18.0.1", "198.18.1.10", "203.0.113.85"]}})
    got = outside_address(SeqRunner([seen]), cfg, pcfg, spec, alloc, Path("/t"), {})
    assert got == IPv4Address("203.0.113.85")
