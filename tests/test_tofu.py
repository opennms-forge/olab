# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import dataclasses
import json
from pathlib import Path

import pytest
import yaml

from olab.allocate import allocate
from olab.config import NumaNode, OutsideNet, load_config
from olab.image import BASE_IMAGE
from olab.spec import load_spec
from olab.tofu import DHCP_WAIT_MINUTES, render_vars
from tests.helpers import write_modified

FIXTURE = Path(__file__).parent / "fixtures" / "core-single.yml"
EXAMPLE = Path(__file__).parent / "fixtures" / "config.example.yml"
ROOT = Path(__file__).parent.parent
PRIVATE_KEY = Path("/keys/id_ed25519")
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOlabTestKeyOnlyForTests olab@example.net"


def _render(tmp_path, provider="proxmox", key=PRIVATE_KEY, cfg=None, spec_file=FIXTURE):
    spec = load_spec(spec_file)
    cfg = cfg or load_config(EXAMPLE).provider(provider)
    pool = "/storage" if cfg.name == "kvm" else None
    return render_vars(
        spec, allocate(spec, cfg, tmp_path), cfg, KEY, ssh_private_key=key, pool_dir=pool
    )


def _kvm_cfg(**changes):
    cfg = load_config(EXAMPLE).provider("kvm")
    if "mgmt_network" in changes:
        mgmt = dataclasses.replace(cfg.mgmt, bridge=None, network=changes.pop("mgmt_network"))
        changes["mgmt"] = mgmt
    return dataclasses.replace(cfg, **changes)


def test_resources_disk_overrides_kind_default(tmp_path):
    def m(d):
        d["components"]["core"]["resources"]["disk"] = "80Gi"

    v = _render(tmp_path, spec_file=write_modified(tmp_path, m))
    assert v["nodes"]["core"]["disk_gb"] == 80


def test_render_core_single_proxmox(tmp_path):
    v = _render(tmp_path)
    core = v["nodes"]["core"]
    assert core["hostname"] == "core-single-core"
    assert (core["memory_mib"], core["vcpu"], core["disk_gb"]) == (16384, 4, 40)
    assert core["vm_id"] == 7001
    nic0, nic2 = core["nics"][0], core["nics"][2]
    assert {k: nic0[k] for k in ("bridge", "vlan", "address", "gateway")} == {
        "bridge": "vmbr0",
        "vlan": None,
        "address": "192.0.2.101",
        "gateway": "192.0.2.1",
    }
    assert {k: nic2[k] for k in ("bridge", "vlan", "address", "gateway")} == {
        "bridge": "vmbr1",
        "vlan": 3001,
        "address": "198.18.1.11",
        "gateway": None,
    }
    assert [n["name"] for n in core["nics"]] == ["ens18", "ens19", "ens20"]
    assert [n["network"] for n in core["nics"]] == ["mgmt", "db", "sim"]
    assert core["routes"] == [{"to": "10.42.0.0/16", "via": "198.18.1.12"}]
    assert core["dns"] == ["192.0.2.1"]
    assert v["networks"] == {"db": {"cidr": "198.18.0.0/24"}, "sim": {"cidr": "198.18.1.0/24"}}
    assert v["admin_user"] == "olab"
    assert v["ssh_public_key"] == KEY
    assert v["template_vm_id"] == 9100
    assert v["proxmox_ssh_username"] == "root"
    assert v["proxmox_ssh_private_key"] == str(PRIVATE_KEY)


def test_private_key_path_is_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    v = _render(tmp_path / "state", key=Path("keys/id_ed25519"))
    assert v["proxmox_ssh_private_key"] == str((tmp_path / "keys" / "id_ed25519").resolve())


def test_default_disk_from_kind(tmp_path):
    nodes = _render(tmp_path)["nodes"]
    assert nodes["database"]["disk_gb"] == 20
    assert nodes["nl6"]["disk_gb"] == 20


def test_render_kvm(tmp_path):
    v = _render(tmp_path, "kvm")
    core = v["nodes"]["core"]
    assert core["vm_id"] is None
    assert [n["name"] for n in core["nics"]] == ["enp1s0", "enp2s0", "enp3s0"]
    assert core["nics"][0]["bridge"] == "br0"
    assert v["base_volume"] == f"/storage/{BASE_IMAGE.name}.qcow2"
    assert v["storage_pool"] == "default"
    assert core["nics"][2]["libvirt_network"] == "olab-core-single-sim"
    assert "proxmox_ssh_private_key" not in v
    assert "template_vm_id" not in v


def test_render_core_single_kvm(tmp_path):
    bridged = _render(tmp_path / "a", cfg=_kvm_cfg())
    mgmt = bridged["nodes"]["core"]["nics"][0]
    assert (mgmt["bridge"], mgmt["libvirt_network"]) == ("br0", None)

    natted = _render(tmp_path / "b", cfg=_kvm_cfg(mgmt_network="olab-mgmt"))
    mgmt = natted["nodes"]["core"]["nics"][0]
    assert (mgmt["bridge"], mgmt["libvirt_network"]) == (None, "olab-mgmt")

    for v in (bridged, natted):
        for node in v["nodes"].values():
            for nic in node["nics"][1:]:
                assert nic["bridge"] is None
                assert nic["libvirt_network"] == f"olab-core-single-{nic['network']}"
        sim = v["nodes"]["nl6"]["nics"][1]
        assert sim["libvirt_network"] == "olab-core-single-sim"


def _macs(v):
    return [nic["mac"] for node in v["nodes"].values() for nic in node["nics"]]


def test_kvm_macs_are_stable_and_unique(tmp_path):
    first = _render(tmp_path / "a", "kvm")
    assert _macs(first) == _macs(_render(tmp_path / "b", "kvm"))
    assert len(set(_macs(first))) == len(_macs(first)) == 7
    for mac in _macs(first):
        assert mac.startswith("52:54:00:") and len(mac) == 17


def test_kvm_macs_differ_between_deployments(tmp_path):
    other = tmp_path / "other-lab.yml"
    other.write_text(FIXTURE.read_text().replace("name: core-single", "name: other-lab"))
    a = _render(tmp_path / "s", "kvm")
    b = _render(tmp_path / "s", "kvm", spec_file=other)
    assert not set(_macs(a)) & set(_macs(b))


def test_proxmox_nics_have_no_mac(tmp_path):
    assert all("mac" not in nic for n in _render(tmp_path)["nodes"].values() for nic in n["nics"])


def test_kvm_libvirt_uri_carries_key_and_host_key_policy(tmp_path):
    v = _render(tmp_path / "a", "kvm")
    assert v["libvirt_uri"] == (
        "qemu+ssh://root@kvm.example.net/system?keyfile=/keys/id_ed25519&known_hosts_verify=ignore"
    )
    cfg = _kvm_cfg(uri="qemu+ssh://root@kvm.example.net/system?socket=/run/libvirt/sock")
    v = _render(tmp_path / "b", cfg=cfg)
    assert v["libvirt_uri"] == (
        "qemu+ssh://root@kvm.example.net/system?socket=/run/libvirt/sock"
        "&keyfile=/keys/id_ed25519&known_hosts_verify=ignore"
    )


def test_no_token_in_vars(tmp_path, monkeypatch):
    token = "root@pam!olab=5f0c1b2e-not-a-real-token"
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", token)
    assert token not in json.dumps(_render(tmp_path))


def test_proxmox_tofu_fixture_matches_render(tmp_path):
    """The tofu test inputs are exactly what render_vars produces for the first lab."""
    fixture = ROOT / "providers" / "proxmox" / "tests" / "core-single.tfvars.json"
    assert json.loads(fixture.read_text()) == _render(tmp_path)


def test_kvm_tofu_fixture_matches_render(tmp_path):
    fixture = ROOT / "providers" / "kvm" / "tests" / "core-single.tfvars.json"
    assert json.loads(fixture.read_text()) == _render(tmp_path, "kvm")


def test_kvm_netplan_does_not_rename_nics():
    main_tf = (Path(__file__).parent.parent / "providers" / "kvm" / "main.tf").read_text()
    assert "set-name" not in main_tf.replace("No rename", "")


def test_vmware_dhcp_wait_matches_the_root():
    """olab's no-lease message names the wait the vSphere root sets for a DHCP outside NIC."""
    main_tf = (ROOT / "providers" / "vmware" / "main.tf").read_text()
    assert f"outside_dhcp ? {DHCP_WAIT_MINUTES} : 0" in main_tf


def test_render_vmware(tmp_path):
    v = _render(tmp_path, "vmware")
    core = v["nodes"]["core"]
    assert core["vm_id"] is None
    assert [n["name"] for n in core["nics"]] == ["ens160", "ens192", "ens224"]
    assert [n["portgroup"] for n in core["nics"]] == [
        "PG-LAB-MGMT",
        "olab-core-single-db",
        "olab-core-single-sim",
    ]
    assert [n["vlan"] for n in core["nics"]] == [None, 3000, 3001]
    assert all(n["bridge"] is None and n["libvirt_network"] is None for n in core["nics"])
    for mac in _macs(v):
        assert mac.startswith("00:50:56:") and len(mac) == 17
        assert int(mac.split(":")[3], 16) <= 0x3F
    assert len(set(_macs(v))) == 7
    assert v["vsphere_server"] == "vcenter.example.net"
    assert v["vsphere_user"] == "olab@vsphere.local"
    assert v["vsphere_insecure"] is False
    assert (v["datacenter"], v["cluster"], v["datastore"]) == ("dc1", "cluster1", "datastore1")
    assert (v["folder"], v["host"], v["switch"]) == ("olab", None, "DSwitch-Lab")
    assert v["template"] == "olab-ubuntu-26.04-20260927"
    assert "proxmox_ssh_private_key" not in v and "libvirt_uri" not in v


def test_other_providers_have_no_portgroup(tmp_path):
    for provider in ("proxmox", "kvm"):
        v = _render(tmp_path / provider, provider)
        assert all("portgroup" not in nic for n in v["nodes"].values() for nic in n["nics"])


def test_no_password_in_vmware_vars(tmp_path, monkeypatch):
    monkeypatch.setenv("VSPHERE_PASSWORD", "vcenter-not-a-real-password")
    assert "vcenter-not-a-real-password" not in json.dumps(_render(tmp_path, "vmware"))


def test_vmware_tofu_fixtures_match_render(tmp_path):
    root = ROOT / "providers" / "vmware" / "tests"
    single = json.loads((root / "core-single.tfvars.json").read_text())
    assert single == _render(tmp_path / "a", "vmware")
    distributed = json.loads((root / "core-minion-kafka.tfvars.json").read_text())
    spec_file = Path(__file__).parent / "fixtures" / "core-minion-kafka.yml"
    assert distributed == _render(tmp_path / "b", "vmware", spec_file=spec_file)


MON_FIXTURE = Path(__file__).parent / "fixtures" / "core-kafka-monitor.yml"
OUTSIDE = {
    "proxmox": OutsideNet(bridge="vmbr2", vlan=20),
    "kvm": OutsideNet(bridge="br1"),
    "vmware": OutsideNet(portgroup="PG-LAB-OUT"),
}
NIC_1 = {"proxmox": "ens19", "kvm": "enp2s0", "vmware": "ens192"}
PROVIDERS = pytest.mark.parametrize("provider", ["proxmox", "kvm", "vmware"])


def _mon_cfg(provider):
    cfg = load_config(EXAMPLE).provider(provider)
    return dataclasses.replace(cfg, outside=OUTSIDE[provider])


def _gateway_data(outside):
    data = yaml.safe_load(MON_FIXTURE.read_text())
    data["components"]["gw"] = {
        "kind": "gateway",
        "version": "1",
        "resources": {"cpu": 1, "memory": "1Gi"},
        "outside": outside,
    }
    return data


def _mon_render(tmp_path, provider, spec_file=None):
    if spec_file is None:
        spec_file = tmp_path / "gateway-lab.yml"
        spec_file.write_text(yaml.safe_dump(_gateway_data({"address": "dhcp"})))
    return _render(tmp_path, cfg=_mon_cfg(provider), spec_file=spec_file)


def _fixed_spec(tmp_path):
    data = _gateway_data(
        {"address": "203.0.113.50/24", "gateway": "203.0.113.1", "dns": ["203.0.113.1"]}
    )
    path = tmp_path / "gateway-fixed.yml"
    path.write_text(yaml.safe_dump(data))
    return path


@PROVIDERS
def test_gateway_outside_nic_last(tmp_path, provider):
    v = _mon_render(tmp_path, provider)
    nic = v["nodes"]["gw"]["nics"][-1]
    assert len(v["nodes"]["gw"]["nics"]) == 2
    assert nic["network"] == "outside"
    assert nic["name"] == NIC_1[provider]
    assert nic["dhcp"] is True
    assert nic["address"] is None and nic["prefix"] is None and nic["gateway"] is None
    out = OUTSIDE[provider]
    assert (nic["bridge"], nic["vlan"], nic["libvirt_network"]) == (
        out.bridge,
        out.vlan,
        out.network,
    )
    if provider == "vmware":
        assert nic["portgroup"] == "PG-LAB-OUT"
        assert v["outside_portgroup"] == "PG-LAB-OUT"
    assert v["nodes"]["gw"]["outside_dhcp"] is True
    assert v["nodes"]["core"]["outside_dhcp"] is False
    assert all(n["dhcp"] is False for n in v["nodes"]["core"]["nics"])


@PROVIDERS
def test_gateway_lab_puts_mgmt_on_the_isolated_network(tmp_path, provider):
    cfg = _mon_cfg(provider)
    v = _mon_render(tmp_path, provider)
    core, gw = v["nodes"]["core"], v["nodes"]["gw"]
    assert core["nics"][0]["network"] == "mgmt"
    assert core["nics"][0]["gateway"] == "198.18.0.1"
    assert core["nics"][0]["prefix"] == 24
    assert core["dns"] == ["198.18.0.1"]
    assert v["nodes"]["monitor"]["dns"] == ["198.18.0.1"]
    assert v["networks"]["mgmt"] == {"cidr": "198.18.0.0/24"}
    assert gw["nics"][0]["gateway"] is None and gw["nics"][0]["address"] == "198.18.0.1"
    assert gw["nics"][1]["network"] == "outside"
    assert set(gw["gateway_boot"]) == {"packages", "files", "runcmd"}
    assert gw["dns"] == [str(d) for d in cfg.mgmt.dns]
    assert all("gateway_boot" not in n for k, n in v["nodes"].items() if k != "gw")
    nic = core["nics"][0]
    name = "olab-core-kafka-monitor-mgmt"
    if provider == "proxmox":
        assert (nic["bridge"], nic["vlan"]) == (cfg.internal_bridge, 3000)
    elif provider == "kvm":
        assert nic["libvirt_network"] == name and nic["bridge"] is None
    else:
        assert nic["portgroup"] == name


@PROVIDERS
def test_gateway_fixed_outside(tmp_path, provider):
    v = _mon_render(tmp_path, provider, spec_file=_fixed_spec(tmp_path))
    gw = v["nodes"]["gw"]
    nic = gw["nics"][-1]
    assert nic["dhcp"] is False
    assert (nic["address"], nic["prefix"], nic["gateway"]) == ("203.0.113.50", 24, "203.0.113.1")
    assert gw["dns"] == ["203.0.113.1"]
    assert gw["outside_dhcp"] is False


@PROVIDERS
def test_monitor_has_no_outside_nic(tmp_path, provider):
    v = _mon_render(tmp_path, provider)
    assert all(n["network"] != "outside" for n in v["nodes"]["monitor"]["nics"])


@PROVIDERS
def test_core_single_tfvars_unchanged(tmp_path, provider):
    """Pinned to the output of the code before gateway labs (f1faae6)."""
    golden = ROOT / "tests" / "fixtures" / f"core-single.tfvars.{provider}.json"
    cfg = load_config(EXAMPLE).provider(provider)
    assert json.loads(golden.read_text()) == _render(tmp_path, cfg=cfg)


@PROVIDERS
def test_no_gateway_keys_without_gateway(tmp_path, provider):
    v = _render(tmp_path, cfg=_mon_cfg(provider))
    assert "outside_portgroup" not in v
    for node in v["nodes"].values():
        assert "outside_dhcp" not in node
        assert all("dhcp" not in nic for nic in node["nics"])


@PROVIDERS
def test_gateway_tofu_fixture_matches_render(tmp_path, provider):
    fixture = ROOT / "providers" / provider / "tests" / "gateway.tfvars.json"
    assert json.loads(fixture.read_text()) == _mon_render(tmp_path, provider)


def _numa_cfg(provider):
    cfg = load_config(EXAMPLE).provider(provider)
    return dataclasses.replace(cfg, numa=(NumaNode("0-3", 4, 32768), NumaNode("4-7", 4, 32768)))


@pytest.mark.parametrize("provider", ["proxmox", "kvm"])
def test_render_numa(tmp_path, provider):
    nodes = _render(tmp_path, cfg=_numa_cfg(provider))["nodes"]
    assert nodes["database"]["numa"] == {"host_node": 0, "cpus": "0-3"}
    assert nodes["core"]["numa"] == {"host_node": 1, "cpus": "4-7"}
    assert nodes["nl6"]["numa"] == {"host_node": 0, "cpus": "0-3"}


@PROVIDERS
def test_no_numa_key_without_numa(tmp_path, provider):
    cfg = load_config(EXAMPLE).provider(provider)
    assert all("numa" not in n for n in _render(tmp_path, cfg=cfg)["nodes"].values())


@pytest.mark.parametrize("provider", ["proxmox", "kvm"])
def test_numa_tofu_fixture_matches_render(tmp_path, provider):
    fixture = ROOT / "providers" / provider / "tests" / "numa.tfvars.json"
    assert json.loads(fixture.read_text()) == _render(tmp_path, cfg=_numa_cfg(provider))


def _measured(tmp_path, provider):
    spec = load_spec(FIXTURE)
    spec.measurement = True
    cfg = load_config(EXAMPLE).provider(provider)
    pool = "/storage" if cfg.name == "kvm" else None
    return render_vars(
        spec, allocate(spec, cfg, tmp_path), cfg, KEY, ssh_private_key=PRIVATE_KEY, pool_dir=pool
    )


def test_vmware_vars_carry_the_measurement_flag(tmp_path):
    assert _measured(tmp_path, "vmware")["measurement"] is True


def test_vmware_vars_of_an_ordinary_lab_are_unchanged(tmp_path):
    assert "measurement" not in _render(tmp_path, "vmware")


def test_only_vmware_gets_the_flag(tmp_path):
    assert "measurement" not in _measured(tmp_path / "a", "kvm")
    assert "measurement" not in _measured(tmp_path / "b", "proxmox")
