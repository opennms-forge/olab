# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from olab import cli
from olab.run import RunError
from tests.helpers import EXAMPLE_API, TOKEN, FakeRunner, kvm_host


def test_check_prints_one_line_per_result_and_exits_0(lab, capsys):
    assert cli.main(["check"], runner=FakeRunner()) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert "ok    providers.proxmox.endpoint  Proxmox API answers" in lines
    token = "ok    providers.proxmox.api_token_env  token may manage VMs on Proxmox VE 9.2.2"
    assert token in lines
    assert "ok    providers.proxmox.storage  500 GiB free" in lines
    assert "ok    providers.proxmox.template_vm_id  template VM 9100 found on pve" in lines
    assert "warn  providers.proxmox.vm_id_range  1 VMs already use ids in the range: 7005" in lines
    # Only warnings come from the networks and vm_ids steps: no bridge line twice.
    assert len([x for x in lines if "providers.proxmox.mgmt.bridge" in x]) == 1
    assert all(x.split()[0] in ("ok", "warn") for x in lines)
    assert TOKEN not in out


def test_check_failure_exits_1_and_names_key(lab, capsys):
    storages = [s for s in EXAMPLE_API["nodes/pve/storage"] if s["storage"] != "local-lvm"]
    lab["api"]({**EXAMPLE_API, "nodes/pve/storage": storages})
    assert cli.main(["check"], runner=FakeRunner()) == 1
    lines = capsys.readouterr().out.splitlines()
    assert "FAIL  providers.proxmox.storage  storage local-lvm not found on pve" in lines


def test_check_kvm_prints_lines_and_exits_0(lab, capsys):
    r = FakeRunner(stdout={"ssh": kvm_host()})
    assert cli.main(["check", "--provider", "kvm"], runner=r) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:6] == [
        "ok    providers.kvm.jump_host  ssh as root@kvm.example.net works",
        "ok    providers.kvm.jump_host  virsh answers",
        "ok    providers.kvm.jump_host  /dev/kvm present",
        "ok    providers.kvm.storage_pool  900.00 GiB free",
        "ok    providers.kvm.mgmt.bridge  bridge br0 found",
        "ok    providers.kvm.storage_pool  base image olab-ubuntu-26.04-20260927 in pool default",
    ]
    # Only warnings come from the networks step: no bridge line twice.
    assert len([x for x in lines if "providers.kvm.mgmt.bridge" in x]) == 1
    assert all(x.split()[0] in ("ok", "warn") for x in lines)
    assert lab["api"].calls == []


def test_check_kvm_networks_warnings_are_printed(lab, capsys):
    ping = lambda a: a[0] == "ssh" and a[-1].startswith("ping ")  # noqa: E731
    r = FakeRunner(fail_on=ping, stdout={"ssh": kvm_host()})
    assert cli.main(["check", "--provider", "kvm"], runner=r) == 0
    lines = capsys.readouterr().out.splitlines()
    hint = "gateway 198.51.100.1 does not answer ping from the jump host"
    assert f"warn  providers.kvm.mgmt.gateway  {hint}" in lines


def test_check_kvm_pool_failure_exits_1(lab, capsys):
    r = FakeRunner(stdout={"ssh": kvm_host({"pool-dumpxml": RunError})})
    assert cli.main(["check", "--provider", "kvm"], runner=r) == 1
    lines = capsys.readouterr().out.splitlines()
    assert "FAIL  providers.kvm.storage_pool  pool default not found, the host has default" in lines
    assert not [x for x in lines if "base image" in x]


def test_check_vmware_says_no_checks(lab, capsys):
    assert cli.main(["check", "--provider", "vmware"], runner=FakeRunner()) == 0
    assert capsys.readouterr().out == "check: no checks for vmware yet\n"
    assert lab["api"].calls == []


def test_check_missing_token_exits_1_and_names_the_variable(lab, monkeypatch, capsys):
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN")
    assert cli.main(["check"], runner=FakeRunner()) == 1
    lines = capsys.readouterr().out.splitlines()
    assert "ok    providers.proxmox.endpoint  Proxmox API answers" in lines
    assert (
        "FAIL  providers.proxmox.api_token_env  environment variable PROXMOX_VE_API_TOKEN "
        "is not set, export it with the proxmox API token"
    ) in lines
    assert all(x.split()[0] in ("ok", "FAIL") for x in lines)
