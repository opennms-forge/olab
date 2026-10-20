# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path

from olab.allocate import allocate
from olab.config import load_config
from olab.image import BASE_IMAGE
from olab.spec import load_spec
from olab.tofu import render_vars

FIXTURE = Path(__file__).parent / "fixtures" / "first-lab.yml"
EXAMPLE = Path(__file__).parent.parent / "docs" / "config.example.yml"
ROOT = Path(__file__).parent.parent
PRIVATE_KEY = Path("/keys/id_ed25519")
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOlabTestKeyOnlyForTests olab@example.net"


def _render(tmp_path, provider="proxmox", key=PRIVATE_KEY):
    spec = load_spec(FIXTURE)
    cfg = load_config(EXAMPLE).provider(provider)
    return render_vars(spec, allocate(spec, cfg, tmp_path), cfg, KEY, ssh_private_key=key)


def test_render_first_lab_proxmox(tmp_path):
    v = _render(tmp_path)
    core = v["nodes"]["core"]
    assert core["hostname"] == "first-lab-core"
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
    assert [n["name"] for n in core["nics"]] == ["ens3", "ens4", "ens5"]
    assert core["nics"][0]["bridge"] == "br0"
    assert v["base_volume"] == f"{BASE_IMAGE.name}.qcow2"
    assert v["storage_pool"] == "default"
    assert core["nics"][2]["libvirt_network"] == "olab-first-lab-sim"
    assert "proxmox_ssh_private_key" not in v
    assert "template_vm_id" not in v


def test_no_token_in_vars(tmp_path, monkeypatch):
    token = "root@pam!olab=5f0c1b2e-not-a-real-token"
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", token)
    assert token not in json.dumps(_render(tmp_path))


def test_proxmox_tofu_fixture_matches_render(tmp_path):
    """The tofu test inputs are exactly what render_vars produces for the first lab."""
    fixture = ROOT / "providers" / "proxmox" / "tests" / "first-lab.tfvars.json"
    assert json.loads(fixture.read_text()) == _render(tmp_path)
