# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Guest NIC names per provider. A leaf module, so any module may import it."""

from __future__ import annotations


def nic_name(provider: str, index: int) -> str:
    """Guest NIC name for NIC `index` (0 is mgmt, then the component's networks in order)."""
    if provider == "proxmox":
        return f"ens{18 + index}"
    if provider == "vmware":
        # vmxnet3 adapters sit 32 PCI slots apart: ens160, ens192, ens224, ens256.
        return f"ens{160 + 32 * index}"
    # q35 + libvirt put NIC n on pcie root port n+1.
    return f"enp{index + 1}s0"
