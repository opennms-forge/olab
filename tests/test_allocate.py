# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from ipaddress import IPv4Address
from pathlib import Path

import pytest

from olab import state
from olab.allocate import AllocationError, allocate, release, used
from olab.config import load_config
from olab.spec import load_spec

FIXTURE = Path(__file__).parent / "fixtures" / "first-lab.yml"
EXAMPLE = Path(__file__).parent.parent / "docs" / "config.example.yml"


def _spec(name="first-lab", count=None):
    spec = load_spec(FIXTURE)
    spec.name = name
    if count:
        spec.components["core"].count = count
    return spec


def _pve():
    return load_config(EXAMPLE).provider("proxmox")


def test_first_lab_layout(tmp_path):
    a = allocate(_spec(), _pve(), tmp_path)
    assert [n.hostname for n in a.nodes] == [
        "first-lab-database",
        "first-lab-core",
        "first-lab-nl6",
    ]
    assert a.networks["db"].cidr.compressed == "198.18.0.0/24"
    assert a.networks["sim"].cidr.compressed == "198.18.1.0/24"
    by = {n.key: n for n in a.nodes}
    assert by["core"].internal == {
        "db": IPv4Address("198.18.0.11"),
        "sim": IPv4Address("198.18.1.11"),
    }
    assert by["nl6"].internal == {"sim": IPv4Address("198.18.1.12")}
    assert by["database"].internal == {"db": IPv4Address("198.18.0.10")}
    assert [str(n.mgmt) for n in a.nodes] == ["192.0.2.100", "192.0.2.101", "192.0.2.102"]
    assert [n.vm_id for n in a.nodes] == [7000, 7001, 7002]
    assert [a.networks["db"].vlan, a.networks["sim"].vlan] == [3000, 3001]
    assert (tmp_path / "deployments" / "first-lab" / "allocation.json").exists()


def test_idempotent(tmp_path):
    first = allocate(_spec(), _pve(), tmp_path)
    assert allocate(_spec(), _pve(), tmp_path) == first


def test_shape_change_errors(tmp_path):
    allocate(_spec(), _pve(), tmp_path)
    with pytest.raises(AllocationError, match="olab down first-lab"):
        allocate(_spec(count=2), _pve(), tmp_path)


def test_second_deployment_is_disjoint(tmp_path):
    first = allocate(_spec(), _pve(), tmp_path)
    path = tmp_path / "deployments" / "first-lab" / "allocation.json"
    before = path.read_bytes()
    other = allocate(_spec("other"), _pve(), tmp_path)
    assert [str(n.mgmt) for n in other.nodes] == ["192.0.2.103", "192.0.2.104", "192.0.2.105"]
    assert [n.vm_id for n in other.nodes] == [7003, 7004, 7005]
    assert [other.networks["db"].vlan, other.networks["sim"].vlan] == [3002, 3003]
    assert other.networks["db"].cidr == first.networks["db"].cidr
    assert path.read_bytes() == before


def test_release_frees_values(tmp_path):
    allocate(_spec(), _pve(), tmp_path)
    release("first-lab", tmp_path)
    assert used(tmp_path, exclude="x") == set()
    again = allocate(_spec("other"), _pve(), tmp_path)
    assert again.nodes[0].vm_id == 7000


def test_exhausted_range_errors(tmp_path):
    pve = _pve()
    mgmt = pve.mgmt.__class__(**{**pve.mgmt.__dict__, "range_end": IPv4Address("192.0.2.101")})
    pve = pve.__class__(**{**pve.__dict__, "mgmt": mgmt})
    with pytest.raises(AllocationError) as ei:
        allocate(_spec(), pve, tmp_path)
    assert "3" in str(ei.value)
    assert "providers.proxmox.mgmt.range" in str(ei.value)
    assert not (tmp_path / "deployments" / "first-lab" / "allocation.json").exists()


def test_exhausted_vlans_errors(tmp_path):
    pve = _pve()
    pve = pve.__class__(**{**pve.__dict__, "vlan_range": (3000, 3000)})
    with pytest.raises(AllocationError, match="providers.proxmox.internal.vlan_range"):
        allocate(_spec(), pve, tmp_path)


def test_count_expansion(tmp_path):
    a = allocate(_spec(count=2), _pve(), tmp_path)
    keys = [n.key for n in a.nodes]
    assert keys == ["database", "core-01", "core-02", "nl6"]
    assert a.nodes[1].hostname == "first-lab-core-01"
    assert a.nodes[2].hostname == "first-lab-core-02"
    assert a.nodes[2].internal["db"] == IPv4Address("198.18.0.12")
    assert a.nodes[3].internal["sim"] == IPv4Address("198.18.1.13")
    assert a.nodes[2].index == 2 and a.nodes[2].component == "core"


def test_kvm_has_no_ids(tmp_path):
    kvm = load_config(EXAMPLE).provider("kvm")
    a = allocate(_spec(), kvm, tmp_path)
    assert {n.vm_id for n in a.nodes} == {None}
    assert {net.vlan for net in a.networks.values()} == {None}


def test_deployment_dir_honours_env(tmp_path, monkeypatch):
    monkeypatch.setenv("OLAB_STATE_DIR", str(tmp_path))
    assert state.deployment_dir("x") == tmp_path / "deployments" / "x"
    assert (tmp_path / "deployments" / "x").is_dir()


def test_sibling_on_other_provider_is_ignored(tmp_path):
    cfg = load_config(EXAMPLE)
    allocate(_spec(), cfg.provider("proxmox"), tmp_path)
    kvm = allocate(_spec("other"), cfg.provider("kvm"), tmp_path)
    assert str(kvm.nodes[0].mgmt) == str(cfg.provider("kvm").mgmt.range_start)
