# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import copy
from dataclasses import replace

import yaml

from olab import cli
from olab.kinds import KINDS
from olab.run import RunError
from tests.helpers import (
    EXAMPLE_API,
    EXAMPLE_INVENTORY,
    FIXTURE,
    GLIBC_ERROR,
    ROOT,
    TOKEN,
    FakeInventory,
    FakeRunner,
    fake_engine,
    kvm_host,
)

VSPHERE_PASSWORD = "vcenter-not-a-real-password"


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


def test_check_vmware_prints_lines_and_exits_0(lab, monkeypatch, capsys):
    monkeypatch.setenv("VSPHERE_PASSWORD", VSPHERE_PASSWORD)
    ping = lambda a: a[0] == "ssh" and a[-1].startswith("ping ")  # noqa: E731
    assert cli.main(["check", "--provider", "vmware"], runner=FakeRunner(fail_on=ping)) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[:3] == [
        "ok    providers.vmware.jump_host  ssh as olab@jump.example.net works",
        "ok    providers.vmware.server  vSphere API answers, version 8.0.3",
        "ok    providers.vmware.user  login works",
    ]
    assert "ok    providers.vmware.datastore  900 GiB free" in lines
    assert "ok    providers.vmware.template  template olab-ubuntu-26.04-20260927 found" in lines
    # The networks step adds its warnings only: no port group line twice.
    hint = "gateway 203.0.113.1 does not answer ping from the jump host"
    assert f"warn  providers.vmware.mgmt.gateway  {hint}" in lines
    assert len([x for x in lines if "providers.vmware.mgmt.portgroup" in x]) == 1
    assert all(x.split()[0] in ("ok", "warn") for x in lines)
    assert VSPHERE_PASSWORD not in out
    assert lab["api"].calls == []


def test_check_vmware_without_jump_host_warns_once(lab, monkeypatch, capsys):
    monkeypatch.setenv("VSPHERE_PASSWORD", VSPHERE_PASSWORD)
    del lab["cfg"]["providers"]["vmware"]["jump_host"]
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    r = FakeRunner()
    assert cli.main(["check", "--provider", "vmware"], runner=r) == 0
    lines = capsys.readouterr().out.splitlines()
    key = lab["cfg"]["ssh_private_key"]
    assert lines[0] == f"ok    ssh_private_key  {key} found"
    assert len([x for x in lines if x.startswith("warn  providers.vmware.jump_host")]) == 1
    assert r.calls == []


def test_check_vmware_datastore_failure_exits_1(lab, monkeypatch, capsys):
    monkeypatch.setenv("VSPHERE_PASSWORD", VSPHERE_PASSWORD)
    data = copy.deepcopy(EXAMPLE_INVENTORY)
    data["dc1"]["datastores"] = {"datastore2": 100}
    lab["vsphere"](FakeInventory(data))
    assert cli.main(["check", "--provider", "vmware"], runner=FakeRunner()) == 1
    lines = capsys.readouterr().out.splitlines()
    assert "FAIL  providers.vmware.datastore  datastore datastore1 not in dc1" in lines
    assert not [x for x in lines if "providers.vmware.template" in x]


def test_check_vmware_login_rejected_logs_in_once(lab, monkeypatch, capsys):
    # vCenter SSO locks the account after a few failures: no second try for the networks.
    monkeypatch.setenv("VSPHERE_PASSWORD", VSPHERE_PASSWORD)
    lab["vsphere"](FakeInventory(EXAMPLE_INVENTORY, login=False))
    assert cli.main(["check", "--provider", "vmware"], runner=FakeRunner()) == 1
    lines = capsys.readouterr().out.splitlines()
    assert "FAIL  providers.vmware.user  login rejected" in lines
    assert len(lab["vsphere"].calls) == 1


def test_check_vmware_without_password_names_the_variable(lab, monkeypatch, capsys):
    monkeypatch.delenv("VSPHERE_PASSWORD", raising=False)
    assert cli.main(["check", "--provider", "vmware"], runner=FakeRunner()) == 1
    lines = capsys.readouterr().out.splitlines()
    assert (
        "FAIL  providers.vmware.password_env  environment variable VSPHERE_PASSWORD "
        "is not set, export it with the vmware password"
    ) in lines
    assert lab["vsphere"].calls == []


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


def _measurement_spec(tmp_path):
    from tests.helpers import FIXTURE

    spec = yaml.safe_load(FIXTURE.read_text())
    spec["measurement"] = True
    path = tmp_path / "measured.yml"
    path.write_text(yaml.safe_dump(spec))
    return path


def test_check_without_a_file_does_not_run_the_measurement_checks(lab, capsys):
    assert cli.main(["check"], runner=FakeRunner()) == 0
    assert "numa" not in capsys.readouterr().out


def test_check_with_a_measurement_spec_reports_the_refusal(lab, capsys):
    # The example proxmox provider has no `numa`, so a measurement lab cannot be held still.
    path = _measurement_spec(lab["tmp"])
    assert cli.main(["check", "-f", str(path)], runner=FakeRunner()) == 1
    assert "providers.proxmox.numa" in capsys.readouterr().out


def test_check_with_an_ordinary_spec_behaves_like_check_without_one(lab, capsys):
    from tests.helpers import FIXTURE

    assert cli.main(["check", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    assert "numa" not in capsys.readouterr().out


def test_check_with_a_missing_file_fails_before_touching_the_hypervisor(lab, capsys):
    r = FakeRunner()
    assert cli.main(["check", "-f", str(lab["tmp"] / "nope.yml")], runner=r) == 2
    assert r.argv0s() == []


def test_check_compose_prints_gate_lines(lab, capsys):
    lab["cfg_path"].write_text(yaml.safe_dump({"providers": {"compose": {}}}))
    r = FakeRunner(stdout={"docker": fake_engine()})
    assert cli.main(["check", "--provider", "compose"], runner=r) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "ok    providers.compose.engine  the engine answers with Docker Engine API 1.51",
        "ok    providers.compose.compose  Docker Compose 5.5.0",
    ]


def test_check_compose_spec_without_avx2_fails(lab, capsys):
    lab["cfg_path"].write_text(yaml.safe_dump({"providers": {"compose": {}}}))
    r = FakeRunner(stdout={"docker": fake_engine(run_error=GLIBC_ERROR)})
    spec = ROOT / "tests" / "fixtures" / "compose-core-single.yml"
    assert cli.main(["check", "--provider", "compose", "-f", str(spec)], runner=r) == 1
    out = capsys.readouterr().out
    assert "FAIL  providers.compose.cpu" in out
    assert "opennms/horizon:37.0.0" in out


def test_check_compose_without_spec_runs_no_probe(lab, capsys):
    lab["cfg_path"].write_text(yaml.safe_dump({"providers": {"compose": {}}}))
    r = FakeRunner(stdout={"docker": fake_engine(run_error=GLIBC_ERROR)})
    assert cli.main(["check", "--provider", "compose"], runner=r) == 0
    assert not [a for a, _, _ in r.calls if a[:2] == ["docker", "run"]]


def test_check_compose_refuses_a_spec_compose_cannot_run(lab, capsys):
    """As for a spec that does not load: the refusal, and no probe of the engine."""
    lab["cfg_path"].write_text(yaml.safe_dump({"providers": {"compose": {}}}))
    r = FakeRunner(stdout={"docker": fake_engine()})
    spec = ROOT / "catalog" / "core-kafka-gateway.yml"
    assert cli.main(["check", "--provider", "compose", "-f", str(spec)], runner=r) == 2
    assert "components.gw.kind" in capsys.readouterr().err
    assert r.calls == []


def test_prepare_compose(lab, capsys):
    lab["cfg_path"].write_text(yaml.safe_dump({"providers": {"compose": {}}}))
    r = FakeRunner()
    assert cli.main(["prepare", "--provider", "compose"], runner=r) == 0
    assert "The compose provider needs no preparation" in capsys.readouterr().out
    assert r.calls == []


def test_check_refuses_a_kind_the_provider_does_not_run(lab, monkeypatch, capsys):
    monkeypatch.setitem(KINDS, "nl6", replace(KINDS["nl6"], providers=frozenset({"compose"})))
    r = FakeRunner()
    assert cli.main(["check", "-f", str(FIXTURE)], runner=r) == 2
    assert "components.nl6.kind" in capsys.readouterr().err
    assert r.calls == []
