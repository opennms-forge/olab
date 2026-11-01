# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Strip the OVF environment from the vSphere template `olab prepare` deploys.

The Ubuntu cloud image OVA carries vApp properties with the ISO transport. A clone inherits
them, vSphere mounts an ovf-env.xml CD at power-on, and cloud-init's ds-identify then picks
the OVF datasource ahead of the VMware one, so the guestinfo keys the vmware root sets are
never read. No pinned collection module removes a vApp configuration, so prepare calls this
module: `python -m olab.vsphere strip-ovf-env --server ... --name <vm>`.

The password comes from the environment variable named by --password-env, never from argv.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any


def ovf_env_strip_spec(vm: Any, vim: Any) -> Any:
    """A reconfigure spec that drops the vApp configuration and every CD-ROM of `vm`."""
    spec = vim.vm.ConfigSpec()
    spec.vAppConfigRemoved = True
    for device in vm.config.hardware.device:
        if isinstance(device, vim.vm.device.VirtualCdrom):
            change = vim.vm.device.VirtualDeviceSpec()
            change.operation = vim.vm.device.VirtualDeviceSpec.Operation.remove
            change.device = device
            spec.deviceChange.append(change)
    return spec


def strip_ovf_env(vm: Any, vim: Any, wait: Any) -> int:
    """Reconfigure `vm` with the strip spec and wait for the task. Returns the CD-ROMs removed."""
    spec = ovf_env_strip_spec(vm, vim)
    wait(vm.ReconfigVM_Task(spec=spec))
    return len(spec.deviceChange)


def _find_vm(content: Any, vim: Any, name: str) -> Any:
    view = content.viewManager.CreateContainerView(content.rootFolder, [vim.VirtualMachine], True)
    try:
        matches = [vm for vm in view.view if vm.name == name]
    finally:
        view.Destroy()
    if len(matches) != 1:
        raise SystemExit(f"expected one VM named {name!r}, found {len(matches)}")
    return matches[0]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m olab.vsphere")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("strip-ovf-env", help="remove the vApp configuration and CD-ROMs of a VM")
    s.add_argument("--server", required=True)
    s.add_argument("--user", required=True)
    s.add_argument("--password-env", required=True, help="environment variable with the password")
    s.add_argument("--insecure", action="store_true", help="accept an unverifiable certificate")
    s.add_argument("--name", required=True, help="VM name")
    args = p.parse_args(argv)

    password = os.environ.get(args.password_env)
    if not password:
        print(f"environment variable {args.password_env} is not set", file=sys.stderr)
        return 2

    from pyVim.connect import Disconnect, SmartConnect
    from pyVim.task import WaitForTask
    from pyVmomi import vim

    # --insecure mirrors the config's `insecure` flag; pyvmomi then skips certificate validation.
    si = SmartConnect(
        host=args.server,
        user=args.user,
        pwd=password,
        disableSslCertValidation=args.insecure,
    )
    try:
        vm = _find_vm(si.RetrieveContent(), vim, args.name)
        removed = strip_ovf_env(vm, vim, WaitForTask)
    finally:
        Disconnect(si)
    print(f"{args.name}: vApp configuration removed, {removed} CD-ROM device(s) removed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
