# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from dataclasses import replace
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

import pytest

from olab import state
from olab.allocate import (
    FIRST_HOST,
    Allocation,
    AllocationError,
    Placement,
    allocate,
    allocate_bundle,
    allocate_compose,
    node_load,
    release,
    used,
)
from olab.config import NumaNode, ProviderConfig, load_config, parse_cpuset
from olab.sizes import Size
from olab.spec import load_spec
from tests.helpers import write_modified

FIXTURE = Path(__file__).parent / "fixtures" / "core-single.yml"
EXAMPLE = Path(__file__).parent / "fixtures" / "config.example.yml"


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
    with pytest.raises(
        AllocationError,
        match=r"providers\.proxmox\.internal\.cidr: 198\.18\.0\.0/24 has 1 free /24 networks, "
        "the lab needs 2",
    ):
        allocate(_spec(), _with_block("198.18.0.0/24"), tmp_path)
    assert not (tmp_path / "deployments" / "core-single" / "allocation.json").exists()


def test_compose_block_counts_free_networks(tmp_path):
    """The message counts the /24s left after other labs, not the size of the block."""
    cfg = replace(_compose(), internal_cidr=IPv4Network("198.18.0.0/23"))
    allocate_compose(_spec(), cfg, tmp_path)
    with pytest.raises(AllocationError, match="198.18.0.0/23 has 0 free /24 networks, the lab"):
        allocate_compose(_spec("other"), cfg, tmp_path)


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


def _gateway_spec(tmp_path, name="gw-lab"):
    def add_gateway(d):
        d["name"] = name
        d["components"]["gw"] = {
            "kind": "gateway",
            "version": "1",
            "resources": {"cpu": 1, "memory": "1Gi"},
            "outside": {"address": "dhcp"},
        }

    src = tmp_path / "spec-src"
    src.mkdir(exist_ok=True)
    return load_spec(write_modified(src, add_gateway))


def test_gateway_lab_gets_isolated_mgmt(tmp_path):
    alloc = allocate(_gateway_spec(tmp_path), _pve(), tmp_path)
    mgmt = alloc.networks["mgmt"]
    assert mgmt.cidr == IPv4Network("198.18.0.0/24") and mgmt.vlan == 3000
    assert alloc.networks["db"].cidr == IPv4Network("198.18.1.0/24")
    assert alloc.networks["db"].vlan == 3001
    gw = next(n for n in alloc.nodes if n.component == "gw")
    assert gw.mgmt == IPv4Address("198.18.0.1") == alloc.gateway_address
    others = [n.mgmt for n in alloc.nodes if n.component != "gw"]
    assert len(set(others)) == len(others)
    assert all(
        a in mgmt.cidr and int(a) >= int(mgmt.cidr.network_address) + FIRST_HOST for a in others
    )
    assert all("mgmt" not in n.internal for n in alloc.nodes)


def test_gateway_lab_leaves_mgmt_range_free(tmp_path):
    pve = _pve()
    allocate(_gateway_spec(tmp_path), pve, tmp_path)
    routed = allocate(_spec(), pve, tmp_path)
    assert routed.nodes[0].mgmt == pve.mgmt.range_start


def test_gateway_lab_reallocates_unchanged(tmp_path):
    first = allocate(_gateway_spec(tmp_path), _pve(), tmp_path)
    assert allocate(_gateway_spec(tmp_path), _pve(), tmp_path) == first


def test_routed_lab_has_no_isolated_mgmt(tmp_path):
    alloc = allocate(_spec(), _pve(), tmp_path)
    assert not alloc.isolated_mgmt and alloc.gateway_address is None


def _mgmt_addrs(alloc):
    return {n.mgmt for n in alloc.nodes}


def test_gateway_labs_get_distinct_mgmt_networks(tmp_path):
    a = allocate(_gateway_spec(tmp_path, "lab-a"), _pve(), tmp_path)
    b = allocate(_gateway_spec(tmp_path, "lab-b"), _pve(), tmp_path)
    assert a.networks["mgmt"].cidr != b.networks["mgmt"].cidr
    assert a.networks["mgmt"].vlan != b.networks["mgmt"].vlan
    assert not _mgmt_addrs(a) & _mgmt_addrs(b)


def test_gateway_lab_mgmt_not_reused_for_its_own_networks(tmp_path):
    allocate(_gateway_spec(tmp_path, "lab-a"), _pve(), tmp_path)
    b = allocate(_gateway_spec(tmp_path, "lab-b"), _pve(), tmp_path)
    cidrs = [n.cidr for n in b.networks.values()]
    assert len(set(cidrs)) == len(cidrs)


def test_released_gateway_mgmt_network_is_reused(tmp_path):
    a = allocate(_gateway_spec(tmp_path, "lab-a"), _pve(), tmp_path)
    b = allocate(_gateway_spec(tmp_path, "lab-b"), _pve(), tmp_path)
    assert b.networks["mgmt"].cidr != a.networks["mgmt"].cidr
    release("lab-a", tmp_path)
    c = allocate(_gateway_spec(tmp_path, "lab-c"), _pve(), tmp_path)
    assert c.networks["mgmt"].cidr == a.networks["mgmt"].cidr


def test_gateway_mgmt_networks_exhausted(tmp_path):
    cfg = _with_block("198.18.0.0/22")
    for name in ("lab-a", "lab-b", "lab-c", "lab-d"):
        allocate(_gateway_spec(tmp_path, name), cfg, tmp_path)
    with pytest.raises(AllocationError, match=r"providers\.proxmox\.internal\.cidr: .*mgmt"):
        allocate(_gateway_spec(tmp_path, "lab-e"), cfg, tmp_path)
    assert not (tmp_path / "deployments" / "lab-e" / "allocation.json").exists()


def test_gateway_labs_on_different_providers_get_distinct_mgmt_networks(tmp_path):
    kvm = load_config(EXAMPLE).provider("kvm")
    a = allocate(_gateway_spec(tmp_path, "lab-a"), kvm, tmp_path)
    b = allocate(_gateway_spec(tmp_path, "lab-b"), _pve(), tmp_path)
    assert a.networks["mgmt"].cidr != b.networks["mgmt"].cidr
    assert not _mgmt_addrs(a) & _mgmt_addrs(b)


def _numa_cfg(provider="proxmox", nodes=(("0-3", 32), ("4-7", 32))):
    cfg = load_config(EXAMPLE).provider(provider)
    return replace(
        cfg, numa=tuple(NumaNode(c, len(parse_cpuset(c, "x")), g * 1024) for c, g in nodes)
    )


def test_nodes_record_size(tmp_path):
    by = {n.key: n for n in allocate(_spec(), _pve(), tmp_path).nodes}
    assert (by["core"].vcpu, by["core"].memory_mib, by["core"].numa) == (4, 16384, None)


def test_numa_spreads_least_loaded(tmp_path):
    # planned order: database 2 vCPUs/4 GiB, core 4/16, nl6 2/4
    a = allocate(_spec(), _numa_cfg(), tmp_path)
    assert [n.numa for n in a.nodes] == [
        Placement(0, "0-3"),
        Placement(1, "4-7"),
        Placement(0, "0-3"),
    ]


def test_numa_count_expands_and_spreads(tmp_path):
    a = allocate(_spec(count=2), _numa_cfg(), tmp_path)
    cores = [n.numa.host_node for n in a.nodes if n.component == "core"]
    assert sorted(cores) == [0, 1]


def test_numa_counts_sibling_lab(tmp_path):
    allocate(_spec("first"), _numa_cfg(), tmp_path)  # loads node0 by 4 vCPU, node1 by 4
    assert node_load(tmp_path, "second", "proxmox") == {0: (4, 8192), 1: (4, 16384)}
    b = allocate(_spec("second"), _numa_cfg(), tmp_path)
    assert b.nodes[0].numa.host_node == 0  # tie on vCPU, node 0 has more free memory


def test_numa_ignores_other_provider_sibling(tmp_path):
    allocate(_spec("first"), _numa_cfg("kvm"), tmp_path)
    assert node_load(tmp_path, "second", "proxmox") == {}


def test_numa_json_round_trip(tmp_path):
    a = allocate(_spec(), _numa_cfg(), tmp_path)
    assert Allocation.from_json(a.to_json()) == a
    assert a.to_json()["nodes"][1]["numa"] == {"host_node": 1, "cpus": "4-7"}


def test_from_json_tolerates_pre_numa_file(tmp_path):
    data = allocate(_spec(), _pve(), tmp_path).to_json()
    for n in data["nodes"]:
        for k in ("vcpu", "memory_mib", "numa"):
            del n[k]
    a = Allocation.from_json(data)
    assert (a.nodes[0].vcpu, a.nodes[0].memory_mib, a.nodes[0].numa) == (0, 0, None)


def test_node_load_ignores_pre_numa_sibling(tmp_path):
    allocate(_spec("old"), _pve(), tmp_path)
    assert node_load(tmp_path, "new", "proxmox") == {}
    assert allocate(_spec("new"), _numa_cfg(), tmp_path).nodes[0].numa.host_node == 0


def test_numa_refuses_oversized_vm(tmp_path):
    spec = _spec()
    spec.components["core"].size = Size(memory_mib=16384, vcpu=8, disk_gb=None)
    with pytest.raises(
        AllocationError, match=r"components\.core\.resources: 8 vCPUs and 16 GiB"
    ) as ei:
        allocate(spec, _numa_cfg(), tmp_path)
    assert "largest node: 4 CPUs, 32 GiB" in str(ei.value)
    assert "shrink the resources" in str(ei.value)
    assert not (tmp_path / "deployments" / "core-single").exists()


def test_numa_refuses_oversized_vm_on_reup(tmp_path):
    allocate(_spec(), _numa_cfg(), tmp_path)
    spec = _spec()
    spec.components["core"].size = Size(memory_mib=16384, vcpu=8, disk_gb=None)
    with pytest.raises(AllocationError, match=r"components\.core\.resources: 8 vCPUs"):
        allocate(spec, _numa_cfg(), tmp_path)


def test_numa_refuses_oversized_memory(tmp_path):
    spec = _spec()
    spec.components["core"].size = Size(memory_mib=65536, vcpu=4, disk_gb=None)
    with pytest.raises(
        AllocationError, match=r"components\.core\.resources: 4 vCPUs and 64 GiB"
    ) as ei:
        allocate(spec, _numa_cfg(), tmp_path)
    assert "largest node: 4 CPUs, 32 GiB" in str(ei.value)


def test_numa_prefers_node_where_memory_fits(tmp_path):
    # node 0: 4 CPUs, 2 GiB; node 1: 3 CPUs, 60 GiB. A VM with 2 vCPUs and 16 GiB must go to node 1.
    cfg = _numa_cfg(nodes=(("0-3", 2), ("4-6", 60)))
    spec = _spec()
    spec.components["database"].size = Size(memory_mib=16384, vcpu=2, disk_gb=None)
    a = allocate(spec, cfg, tmp_path)
    assert next(n for n in a.nodes if n.key == "database").numa.host_node == 1


def test_numa_overcommit_allowed(tmp_path):
    spec = _spec(count=4)  # 4 cores of 4 vCPU on two 4-CPU nodes
    a = allocate(spec, _numa_cfg(), tmp_path)
    assert all(n.numa is not None for n in a.nodes)


def test_numa_placement_kept_on_reup(tmp_path):
    first = allocate(_spec(), _numa_cfg(), tmp_path)
    moved = _numa_cfg(nodes=(("8-11", 32), ("12-15", 32)))
    assert allocate(_spec(), moved, tmp_path) == first


def test_existing_pinned_lab_refused_without_numa(tmp_path):
    allocate(_spec(), _numa_cfg(), tmp_path)
    with pytest.raises(
        AllocationError, match="is pinned to NUMA nodes; restore providers.proxmox.numa"
    ):
        allocate(_spec(), _pve(), tmp_path)


def test_existing_unplaced_lab_refused_when_numa_added(tmp_path):
    allocate(_spec(), _pve(), tmp_path)
    with pytest.raises(AllocationError, match="was created without NUMA placement"):
        allocate(_spec(), _numa_cfg(), tmp_path)


def _measured(name="core-single", measurement=True):
    spec = _spec(name)
    spec.measurement = measurement
    return spec


REFUSED = "is a measurement and has state from an earlier `olab up`"


def test_a_measurement_lab_allocates_the_first_time(tmp_path):
    assert allocate(_measured(), _pve(), tmp_path).measurement is True


def test_up_on_a_live_measurement_lab_is_refused(tmp_path):
    allocate(_measured(), _pve(), tmp_path)
    with pytest.raises(AllocationError, match=REFUSED):
        allocate(_measured(), _pve(), tmp_path)


def test_dropping_the_mark_from_a_live_lab_is_refused(tmp_path):
    allocate(_measured(), _pve(), tmp_path)
    with pytest.raises(AllocationError, match=REFUSED):
        allocate(_measured(measurement=False), _pve(), tmp_path)


def test_adding_the_mark_to_a_live_lab_is_refused(tmp_path):
    allocate(_measured(measurement=False), _pve(), tmp_path)
    with pytest.raises(AllocationError, match=REFUSED):
        allocate(_measured(), _pve(), tmp_path)


def test_an_ordinary_lab_still_reallocates(tmp_path):
    first = allocate(_measured(measurement=False), _pve(), tmp_path)
    assert allocate(_measured(measurement=False), _pve(), tmp_path).nodes == first.nodes


def test_the_refusal_names_the_deployment_and_olab_down(tmp_path):
    allocate(_measured("bench"), _pve(), tmp_path)
    with pytest.raises(AllocationError) as ei:
        allocate(_measured("bench"), _pve(), tmp_path)
    assert str(ei.value) == (
        "deployment bench is a measurement and has state from an earlier `olab up`; "
        "run `olab down bench` first"
    )


def test_an_allocation_written_before_this_change_is_not_a_measurement():
    data = Allocation("kvm", "lab", [], {}).to_json()
    del data["measurement"]
    assert Allocation.from_json(data).measurement is False


def _compose():
    return ProviderConfig(name="compose", jump_host=None, mgmt=None)


def test_compose_nodes_have_no_mgmt(tmp_path):
    a = allocate_compose(_spec(), _compose(), tmp_path)
    for n in a.nodes:
        assert n.mgmt is None
        assert n.vm_id is None
        assert list(n.internal) == _spec().components[n.component].networks


def test_compose_first_lab_gets_first_block(tmp_path):
    a = allocate_compose(_spec(), _compose(), tmp_path)
    assert a.port_base == 18000
    assert a.networks["db"].cidr.compressed == "198.18.0.0/24"
    assert a.networks["sim"].cidr.compressed == "198.18.1.0/24"


def test_compose_second_lab_avoids_first(tmp_path):
    first = allocate_compose(_spec(), _compose(), tmp_path)
    second = allocate_compose(_spec("other"), _compose(), tmp_path)
    assert second.port_base == 18100
    assert {n.cidr for n in second.networks.values()}.isdisjoint(
        {n.cidr for n in first.networks.values()}
    )


def test_compose_subnets_ignore_vm_labs(tmp_path):
    allocate(_spec("vm-lab"), _pve(), tmp_path)
    a = allocate_compose(_spec(), _compose(), tmp_path)
    assert a.networks["db"].cidr.compressed == "198.18.0.0/24"


def test_compose_blocks_exhausted(tmp_path):
    for i in range(10):
        allocate_compose(_spec(f"lab{i}"), _compose(), tmp_path)
    with pytest.raises(AllocationError, match="18000-18999"):
        allocate_compose(_spec("lab10"), _compose(), tmp_path)


def test_compose_avoids_engine_subnets(tmp_path):
    # A /25 inside the first /24 overlaps it as much as the /24 itself.
    avoid = {IPv4Network("198.18.0.128/25"), IPv4Network("198.18.1.0/24")}
    a = allocate_compose(_spec(), _compose(), tmp_path, avoid)
    assert a.networks["db"].cidr.compressed == "198.18.2.0/24"
    assert a.networks["sim"].cidr.compressed == "198.18.3.0/24"


def test_compose_rerun_keeps_allocation_on_engine(tmp_path):
    first = allocate_compose(_spec(), _compose(), tmp_path)
    own = {n.cidr for n in first.networks.values()}
    assert allocate_compose(_spec(), _compose(), tmp_path, own) == first


def test_compose_realloc_is_stable(tmp_path):
    assert allocate_compose(_spec(), _compose(), tmp_path) == allocate_compose(
        _spec(), _compose(), tmp_path
    )


def test_allocation_json_without_port_base(tmp_path):
    data = allocate(_spec(), _pve(), tmp_path).to_json()
    data.pop("port_base", None)
    assert Allocation.from_json(data).port_base is None


def test_vm_lab_after_compose_lab_keeps_first_subnets(tmp_path):
    allocate_compose(_spec("compose-lab"), _compose(), tmp_path)
    a = allocate(_spec(), _pve(), tmp_path)
    assert a.networks["db"].cidr.compressed == "198.18.0.0/24"


def test_vm_allocation_takes_no_engine_subnets():
    """Only a compose lab has an engine whose networks it must avoid."""
    import inspect

    assert "avoid_subnets" not in inspect.signature(allocate).parameters
    assert "avoid_subnets" in inspect.signature(allocate_compose).parameters


def test_bundle_allocation_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    spec = load_spec(FIXTURE.parent / "compose-flows.yml")
    alloc = allocate_bundle(spec, IPv4Network("198.19.0.0/16"))
    assert alloc == allocate_bundle(spec, IPv4Network("198.19.0.0/16"))
    assert [str(n.cidr) for n in alloc.networks.values()] == [
        f"198.19.{i}.0/24" for i in range(len(spec.networks))
    ]
    assert alloc.provider == "compose"
    assert alloc.port_base is None
    assert list(tmp_path.iterdir()) == []
