# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""The vApp strip, against a fake VM so no vCenter is needed."""

from types import SimpleNamespace

from pyVmomi import vim

from olab import vsphere


class FakeVm:
    def __init__(self, devices):
        self.name = "olab-ubuntu-26.04-20260927"
        self.config = SimpleNamespace(hardware=SimpleNamespace(device=devices))
        self.specs = []

    def ReconfigVM_Task(self, spec):  # noqa: N802 (pyvmomi's spelling)
        self.specs.append(spec)
        return f"task-{len(self.specs)}"


def test_strip_removes_vapp_config_and_every_cdrom():
    cdrom_a, cdrom_b, disk = (
        vim.vm.device.VirtualCdrom(),
        vim.vm.device.VirtualCdrom(),
        vim.vm.device.VirtualDisk(),
    )
    vm = FakeVm([disk, cdrom_a, cdrom_b])
    waited = []
    removed = vsphere.strip_ovf_env(vm, vim, waited.append)
    assert removed == 2
    assert waited == ["task-1"]
    spec = vm.specs[0]
    assert spec.vAppConfigRemoved is True
    assert [c.device for c in spec.deviceChange] == [cdrom_a, cdrom_b]
    assert all(c.operation == "remove" for c in spec.deviceChange)


def test_strip_without_cdrom_still_removes_vapp_config():
    vm = FakeVm([vim.vm.device.VirtualDisk()])
    assert vsphere.strip_ovf_env(vm, vim, lambda task: None) == 0
    assert vm.specs[0].vAppConfigRemoved is True
    assert list(vm.specs[0].deviceChange) == []


def test_main_refuses_without_password(monkeypatch, capsys):
    monkeypatch.delenv("VSPHERE_PASSWORD", raising=False)
    argv = [
        "strip-ovf-env",
        "--server",
        "vc",
        "--user",
        "u",
        "--password-env",
        "VSPHERE_PASSWORD",
        "--name",
        "t",
    ]
    assert vsphere.main(argv) == 2
    assert "VSPHERE_PASSWORD" in capsys.readouterr().err
