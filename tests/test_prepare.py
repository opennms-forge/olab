# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
import re
import shlex

import pytest
import yaml

from olab import cli
from olab.image import BASE_IMAGE
from tests.helpers import ROOT, TOKEN, FakeRunner

PLAYBOOKS = [
    ROOT / "ansible" / "prepare-kvm.yml",
    ROOT / "ansible" / "prepare-proxmox.yml",
    ROOT / "ansible" / "prepare-vmware.yml",
]
NETWORK_CHANGES = ("ifreload", "ifup", "ifdown", "/etc/network", "bridge-vlan-aware")


def _tasks(path):
    for play in yaml.safe_load(path.read_text()):
        for key in ("pre_tasks", "tasks", "post_tasks", "handlers"):
            yield from _flatten(play.get(key) or [])


def _flatten(tasks):
    for t in tasks:
        yield t
        for key in ("block", "rescue", "always"):
            yield from _flatten(t.get(key) or [])


class CapturingRunner(FakeRunner):
    """Records the extra-vars file content, which prepare deletes after the run."""

    def __init__(self, fail_on=None):
        super().__init__(fail_on)
        self.extra_vars = None

    def run(self, argv, env=None, cwd=None, *, quiet=False):
        for a in argv:
            if a.startswith("@"):
                with open(a[1:]) as f:
                    self.extra_vars = json.load(f)
        super().run(argv, env, cwd, quiet=quiet)


def test_base_image_is_dated():
    assert re.search(r"/release-\d{8}/", BASE_IMAGE.url)
    assert "current" not in BASE_IMAGE.url
    assert len(BASE_IMAGE.sha256) == 64
    assert BASE_IMAGE.name.endswith(re.search(r"release-(\d{8})", BASE_IMAGE.url).group(1))


def test_prepare_proxmox_never_touches_network():
    path = ROOT / "ansible" / "prepare-proxmox.yml"
    for task in _tasks(path):
        assert "community.general.interfaces_file" not in task
        for mod in ("ansible.builtin.template", "template", "ansible.builtin.copy", "copy"):
            dest = str((task.get(mod) or {}).get("dest", "")) if mod in task else ""
            assert not dest.startswith("/etc/network"), task
    text = path.read_text()
    assert "ifreload" not in text and "ifup" not in text


@pytest.mark.parametrize("path", PLAYBOOKS, ids=lambda p: p.name)
def test_playbooks_never_change_host_networking(path):
    for task in _tasks(path):
        assert "community.general.interfaces_file" not in task
        body = yaml.safe_dump(task)
        for word in NETWORK_CHANGES:
            assert word not in body, (word, task.get("name"))


def test_prepare_passes_jump_host(lab):
    r = CapturingRunner()
    assert cli.main(["prepare"], runner=r) == 0
    assert len(r.calls) == 1
    argv, env, _ = r.calls[0]
    assert argv[:5] == ["ansible-playbook", "-i", "pve.example.net,", "-u", "root"]
    assert argv[-1] == str(ROOT / "ansible" / "prepare-proxmox.yml")
    common = shlex.split(argv[argv.index("--ssh-common-args") + 1])
    assert "BatchMode=yes" in common
    assert common[common.index("-i") + 1] == lab["cfg"]["ssh_private_key"]
    assert not any("ProxyCommand" in a for a in common)
    assert env["ANSIBLE_CONFIG"] == str(ROOT / "ansible" / "ansible.cfg")
    assert "ANSIBLE_COLLECTIONS_PATH" in env
    assert "PROXMOX_VE_API_TOKEN" not in env
    assert TOKEN not in " ".join(argv)


def test_prepare_proxmox_extra_vars(lab):
    r = CapturingRunner()
    assert cli.main(["prepare", "--provider", "proxmox"], runner=r) == 0
    ev = r.extra_vars
    assert ev["olab_image_url"] == BASE_IMAGE.url
    assert ev["olab_image_sha256"] == BASE_IMAGE.sha256
    assert ev["olab_image_name"] == BASE_IMAGE.name
    assert ev["olab_mgmt_bridge"] == "vmbr0"
    assert ev["olab_internal_bridge"] == "vmbr1"
    assert ev["olab_storage"] == "local-lvm"
    assert ev["olab_vm_id_start"] == 7000
    assert TOKEN not in json.dumps(ev)
    # The extra-vars file is gone after the run.
    assert not [p for p in lab["state"].rglob("*") if p.is_file()]


def test_prepare_kvm_bridge(lab):
    r = CapturingRunner()
    assert cli.main(["prepare", "--provider", "kvm"], runner=r) == 0
    argv = r.calls[0][0]
    assert argv[:5] == ["ansible-playbook", "-i", "kvm.example.net,", "-u", "root"]
    assert argv[-1] == str(ROOT / "ansible" / "prepare-kvm.yml")
    ev = r.extra_vars
    assert ev["olab_storage_pool"] == "default"
    assert ev["olab_mgmt_bridge"] == "br0"
    assert ev["olab_mgmt_network"] is None
    assert ev["olab_mgmt_bridge_name"] is None
    assert ev["olab_image_name"] == BASE_IMAGE.name


def test_prepare_kvm_network(lab):
    cfg = lab["cfg"]
    mgmt = cfg["providers"]["kvm"]["mgmt"]
    del mgmt["bridge"]
    mgmt["network"] = "olab-mgmt"
    lab["cfg_path"].write_text(yaml.safe_dump(cfg))
    r = CapturingRunner()
    assert cli.main(["prepare", "--provider", "kvm"], runner=r) == 0
    ev = r.extra_vars
    assert ev["olab_mgmt_bridge"] is None
    assert ev["olab_mgmt_network"] == "olab-mgmt"
    assert ev["olab_mgmt_gateway"] == "198.51.100.1"
    assert ev["olab_mgmt_prefix"] == 24
    # olab + the first 7 hex digits of sha1("olab-mgmt") (#199).
    assert ev["olab_mgmt_bridge_name"] == "olabe6e9404"


def test_prepare_jump_host_port_and_no_user(lab):
    cfg = lab["cfg"]
    cfg["providers"]["kvm"]["jump_host"] = "kvm.example.net:2222"
    lab["cfg_path"].write_text(yaml.safe_dump(cfg))
    r = FakeRunner()
    assert cli.main(["prepare", "--provider", "kvm"], runner=r) == 0
    argv = r.calls[0][0]
    assert argv[:3] == ["ansible-playbook", "-i", "kvm.example.net:2222,"]
    assert "-u" not in argv


def test_prepare_does_not_need_token(lab, monkeypatch):
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN")
    assert cli.main(["prepare"], runner=FakeRunner()) == 0


def test_prepare_unknown_provider_exit_2(lab, capsys):
    r = FakeRunner()
    assert cli.main(["prepare", "--provider", "nope"], runner=r) == 2
    assert r.calls == []
    assert "nope" in capsys.readouterr().err


def test_prepare_missing_config_exit_2(lab, monkeypatch, capsys):
    monkeypatch.setenv("OLAB_CONFIG", str(lab["tmp"] / "missing.yml"))
    r = FakeRunner()
    assert cli.main(["prepare"], runner=r) == 2
    assert r.calls == []


def test_prepare_failed_playbook_exit_1(lab):
    r = FakeRunner(fail_on="ansible-playbook")
    assert cli.main(["prepare"], runner=r) == 1
    assert not [p for p in lab["state"].rglob("*") if p.is_file()]


def test_prepare_vmware_runs_locally_with_password_in_env(lab, monkeypatch):
    monkeypatch.setenv("VSPHERE_PASSWORD", "vcenter-not-a-real-password")
    r = CapturingRunner()
    assert cli.main(["prepare", "--provider", "vmware"], runner=r) == 0
    argv, env, _ = r.calls[0]
    assert argv[:5] == ["ansible-playbook", "-i", "localhost,", "-c", "local"]
    assert argv[-1] == str(ROOT / "ansible" / "prepare-vmware.yml")
    assert "--ssh-common-args" not in argv and "-u" not in argv
    assert env["VSPHERE_PASSWORD"] == "vcenter-not-a-real-password"
    assert "vcenter-not-a-real-password" not in " ".join(argv)
    ev = r.extra_vars
    assert "vcenter-not-a-real-password" not in json.dumps(ev)
    assert ev["olab_vsphere_server"] == "vcenter.example.net"
    assert ev["olab_vsphere_password_env"] == "VSPHERE_PASSWORD"
    assert ev["olab_ova_url"] == BASE_IMAGE.ova_url
    assert ev["olab_ova_sha256"] == BASE_IMAGE.ova_sha256
    assert ev["olab_image_name"] == BASE_IMAGE.name
    assert (ev["olab_cluster"], ev["olab_host"], ev["olab_folder"]) == ("cluster1", None, "olab")
    assert ev["olab_mgmt_portgroup"] == "PG-LAB-MGMT"
    assert "olab_mgmt_bridge" not in ev and "olab_image_url" not in ev


def test_prepare_vmware_needs_the_password(lab, monkeypatch, capsys):
    monkeypatch.delenv("VSPHERE_PASSWORD", raising=False)
    r = FakeRunner()
    assert cli.main(["prepare", "--provider", "vmware"], runner=r) == 2
    assert r.calls == []
    assert "VSPHERE_PASSWORD" in capsys.readouterr().err


def test_ova_matches_the_base_image_release():
    assert BASE_IMAGE.ova_url.rsplit("/", 1)[0] == BASE_IMAGE.url.rsplit("/", 1)[0]
    assert BASE_IMAGE.ova_url.endswith(".ova") and len(BASE_IMAGE.ova_sha256) == 64


@pytest.mark.parametrize("path", PLAYBOOKS[:2], ids=lambda p: p.name)
def test_prepare_prints_numa_topology(path):
    names = [t.get("name") for t in _tasks(path)]
    assert "Read the NUMA topology" in names and "Show the NUMA topology" in names
    read = next(t for t in _tasks(path) if t.get("name") == "Read the NUMA topology")
    assert "lscpu" in json.dumps(read)
    assert read["changed_when"] is False
