# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from dataclasses import replace
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

import pytest

from olab import state
from olab.allocate import AllocationError, allocate, release, used
from olab.config import load_config
from olab.spec import load_spec

FIXTURE = Path(__file__).parent / "fixtures" / "core-single.yml"
EXAMPLE = Path(__file__).parent.parent / "docs" / "config.example.yml"


def _spec(name="core-single", count=None):
    spec = load_spec(FIXTURE)
    spec.name = name
    if count:
        spec.components["core"].count = count
    return spec


def _pve():
    return load_config(EXAMPLE).provider("proxmox")


def test_core_single_layout(tmp_path):
    a = allocate(_spec(), _pve(), tmp_path)
    assert [n.hostname for n in a.nodes] == [
        "core-single-database",
        "core-single-core",
        "core-single-nl6",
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
    assert (tmp_path / "deployments" / "core-single" / "allocation.json").exists()


def test_idempotent(tmp_path):
    first = allocate(_spec(), _pve(), tmp_path)
    assert allocate(_spec(), _pve(), tmp_path) == first


def test_shape_change_errors(tmp_path):
    allocate(_spec(), _pve(), tmp_path)
    with pytest.raises(AllocationError, match="olab down core-single"):
        allocate(_spec(count=2), _pve(), tmp_path)


def test_second_deployment_is_disjoint(tmp_path):
    first = allocate(_spec(), _pve(), tmp_path)
    path = tmp_path / "deployments" / "core-single" / "allocation.json"
    before = path.read_bytes()
    other = allocate(_spec("other"), _pve(), tmp_path)
    assert [str(n.mgmt) for n in other.nodes] == ["192.0.2.103", "192.0.2.104", "192.0.2.105"]
    assert [n.vm_id for n in other.nodes] == [7003, 7004, 7005]
    assert [other.networks["db"].vlan, other.networks["sim"].vlan] == [3002, 3003]
    assert other.networks["db"].cidr == first.networks["db"].cidr
    assert path.read_bytes() == before


def test_release_frees_values(tmp_path):
    allocate(_spec(), _pve(), tmp_path)
    release("core-single", tmp_path)
    assert used(tmp_path, exclude="x") == set()
    again = allocate(_spec("other"), _pve(), tmp_path)
    assert again.nodes[0].vm_id == 7000


def test_exhausted_range_errors(tmp_path):
    pve = _pve()
    pve = replace(pve, mgmt=replace(pve.mgmt, range_end=IPv4Address("192.0.2.101")))
    with pytest.raises(AllocationError) as ei:
        allocate(_spec(), pve, tmp_path)
    assert "3" in str(ei.value)
    assert "providers.proxmox.mgmt.range" in str(ei.value)
    assert not (tmp_path / "deployments" / "core-single" / "allocation.json").exists()


def test_exhausted_vlans_errors(tmp_path):
    pve = _pve()
    pve = replace(pve, vlan_range=(3000, 3000))
    with pytest.raises(AllocationError, match="providers.proxmox.internal.vlan_range"):
        allocate(_spec(), pve, tmp_path)


def test_count_expansion(tmp_path):
    a = allocate(_spec(count=2), _pve(), tmp_path)
    keys = [n.key for n in a.nodes]
    assert keys == ["database", "core-01", "core-02", "nl6"]
    assert a.nodes[1].hostname == "core-single-core-01"
    assert a.nodes[2].hostname == "core-single-core-02"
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


def test_mgmt_blocks_across_providers(tmp_path):
    cfg = load_config(EXAMPLE)
    pve = cfg.provider("proxmox")
    first = allocate(_spec(), pve, tmp_path)
    kvm = cfg.provider("kvm")
    kvm = replace(
        kvm, mgmt=replace(kvm.mgmt, range_start=pve.mgmt.range_start, range_end=pve.mgmt.range_end)
    )
    other = allocate(_spec("other"), kvm, tmp_path)
    assert not {n.mgmt for n in other.nodes} & {n.mgmt for n in first.nodes}
    assert [str(n.mgmt) for n in other.nodes] == ["192.0.2.103", "192.0.2.104", "192.0.2.105"]
    assert {n.vm_id for n in other.nodes} == {None}
    assert {n.vlan for n in other.networks.values()} == {None}
    third = allocate(_spec("third"), pve, tmp_path)
    assert [n.vm_id for n in third.nodes] == [7003, 7004, 7005]
    assert [third.networks["db"].vlan, third.networks["sim"].vlan] == [3002, 3003]


def test_stray_file_in_deployments_is_ignored(tmp_path):
    (tmp_path / "deployments").mkdir()
    (tmp_path / "deployments" / ".DS_Store").write_text("x")
    assert allocate(_spec(), _pve(), tmp_path).nodes[0].vm_id == 7000


def test_corrupt_sibling_errors(tmp_path):
    bad = tmp_path / "deployments" / "broken"
    bad.mkdir(parents=True)
    (bad / "allocation.json").write_text("{not json")
    with pytest.raises(AllocationError, match="broken/allocation.json: unreadable"):
        allocate(_spec(), _pve(), tmp_path)


def test_other_provider_message(tmp_path):
    cfg = load_config(EXAMPLE)
    allocate(_spec(), cfg.provider("proxmox"), tmp_path)
    with pytest.raises(AllocationError, match="exists on provider proxmox"):
        allocate(_spec(), cfg.provider("kvm"), tmp_path)


def test_vmware_vlans_disjoint_and_no_vm_ids(tmp_path):
    vmw = load_config(EXAMPLE).provider("vmware")
    first = allocate(_spec(), vmw, tmp_path)
    assert [first.networks[n].vlan for n in ("db", "sim")] == [3000, 3001]
    assert all(n.vm_id is None for n in first.nodes)
    distributed = load_spec(FIXTURE.parent / "core-minion-kafka.yml")
    second = allocate(distributed, vmw, tmp_path)
    assert [second.networks[n].vlan for n in ("db", "msgbus", "sim")] == [3002, 3003, 3004]
    assert first.provider == second.provider == "vmware"


def _with_block(cidr):
    return replace(_pve(), internal_cidr=IPv4Network(cidr))


def test_internal_block_from_config(tmp_path):
    a = allocate(_spec(), _with_block("198.19.0.0/16"), tmp_path)
    assert a.networks["db"].cidr.compressed == "198.19.0.0/24"
    assert a.networks["sim"].cidr.compressed == "198.19.1.0/24"
    by = {n.key: n for n in a.nodes}
    assert by["core"].internal == {
        "db": IPv4Address("198.19.0.11"),
        "sim": IPv4Address("198.19.1.11"),
    }


def test_internal_block_too_small(tmp_path):
    with pytest.raises(AllocationError, match=r"providers\.proxmox\.internal\.cidr: need 2"):
        allocate(_spec(), _with_block("198.18.0.0/24"), tmp_path)
    assert not (tmp_path / "deployments" / "core-single" / "allocation.json").exists()


def _with_mgmt(**changes):
    pve = _pve()
    return replace(pve, mgmt=replace(pve.mgmt, **changes))


def test_default_block_overlapping_mgmt(tmp_path):
    cfg = _with_mgmt(cidr=IPv4Network("198.18.1.0/24"))
    with pytest.raises(AllocationError, match=r"internal\.cidr: 198\.18\.1\.0/24 overlaps mgmt"):
        allocate(_spec(), cfg, tmp_path)
    assert not (tmp_path / "deployments" / "core-single" / "allocation.json").exists()


def test_unused_part_of_block_may_hold_mgmt(tmp_path):
    a = allocate(_spec(), _with_mgmt(cidr=IPv4Network("198.18.200.0/24")), tmp_path)
    assert a.networks["sim"].cidr.compressed == "198.18.1.0/24"


def test_block_holding_mgmt_dns(tmp_path):
    cfg = _with_mgmt(dns=[IPv4Address("198.18.1.53")])
    with pytest.raises(AllocationError, match=r"internal\.cidr: 198\.18\.1\.0/24 holds mgmt DNS"):
        allocate(_spec(), cfg, tmp_path)


def test_existing_allocation_keeps_block(tmp_path):
    first = allocate(_spec(), _pve(), tmp_path)
    assert allocate(_spec(), _with_block("198.19.0.0/16"), tmp_path) == first


def test_adding_monitoring_to_existing_lab_refused(tmp_path):
    fixtures = Path(__file__).parent / "fixtures"
    base = load_spec(fixtures / "core-kafka-monitor.yml")
    plain = replace(base, components={k: v for k, v in base.components.items() if k != "monitor"})
    allocate(plain, _pve(), tmp_path)
    with pytest.raises(AllocationError, match="run `olab down"):
        allocate(base, _pve(), tmp_path)
