# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Render the concrete OpenTofu inputs for a deployment.

The result is written to tofu/olab.auto.tfvars.json. It never holds the API token:
the CLI passes that as TF_VAR_proxmox_api_token.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from olab.allocate import Allocation
from olab.config import ProviderConfig
from olab.image import BASE_IMAGE
from olab.sizes import SIZES
from olab.spec import Spec
from olab.wiring import nic_name, routes

ADMIN_USER = "olab"


def _nics(spec: Spec, alloc: Allocation, cfg: ProviderConfig, node) -> list[dict[str, Any]]:
    """NIC 0 is mgmt, then the component's networks in spec order."""
    mgmt = cfg.mgmt
    nics = [
        {
            "name": nic_name(cfg.name, 0),
            "network": "mgmt",
            "address": str(node.mgmt),
            "prefix": mgmt.cidr.prefixlen,
            "gateway": str(mgmt.gateway),
            "bridge": mgmt.bridge,
            "vlan": mgmt.vlan,
            "libvirt_network": mgmt.network,
        }
    ]
    for i, name in enumerate(spec.components[node.component].networks, start=1):
        net = alloc.networks[name]
        nics.append(
            {
                "name": nic_name(cfg.name, i),
                "network": name,
                "address": str(node.internal[name]),
                "prefix": net.cidr.prefixlen,
                "gateway": None,
                "bridge": cfg.internal_bridge if cfg.name == "proxmox" else None,
                "vlan": net.vlan,
                "libvirt_network": f"olab-{alloc.deployment}-{name}" if cfg.name == "kvm" else None,
            }
        )
    return nics


def _provider_keys(cfg: ProviderConfig, ssh_private_key: Path) -> dict[str, Any]:
    if cfg.name == "proxmox":
        user, sep, _ = cfg.jump_host.partition("@")
        return {
            "proxmox_endpoint": cfg.endpoint,
            "proxmox_insecure": cfg.insecure,
            "proxmox_ssh_username": user if sep else "root",
            "proxmox_ssh_private_key": str(Path(ssh_private_key).expanduser().resolve()),
            "proxmox_node": cfg.node,
            "storage": cfg.storage,
            "snippets_datastore": cfg.snippets_datastore,
            "template_vm_id": cfg.template_vm_id,
        }
    return {"storage_pool": cfg.storage_pool, "base_volume": f"{BASE_IMAGE.name}.qcow2"}


def render_vars(
    spec: Spec,
    alloc: Allocation,
    provider_cfg: ProviderConfig,
    ssh_public_key: str,
    *,
    ssh_private_key: Path,
) -> dict[str, Any]:
    """Return the tfvars for this deployment.

    `ssh_public_key` is the key text authorized on every node.
    `ssh_private_key` is the path of the user's private key (config `ssh_private_key`).
    On Proxmox the provider uploads snippets over SSH with it; tofu runs without an agent.
    It is rendered as an absolute path, because the container mounts it at the same path.
    """
    node_routes = routes(spec, alloc)
    nodes = {}
    for node in alloc.nodes:
        comp = spec.components[node.component]
        memory_mib, vcpu = SIZES[comp.size]
        nodes[node.key] = {
            "hostname": node.hostname,
            "memory_mib": memory_mib,
            "vcpu": vcpu,
            "disk_gb": comp.disk_gb or comp.kind.default_disk_gb,
            "vm_id": node.vm_id,
            "nics": _nics(spec, alloc, provider_cfg, node),
            "routes": [{"to": to, "via": via} for to, via in node_routes[node.hostname]],
            "dns": [str(d) for d in provider_cfg.mgmt.dns],
        }
    return {
        "deployment": alloc.deployment,
        "nodes": nodes,
        "networks": {n.name: {"cidr": str(n.cidr)} for n in alloc.networks.values()},
        "ssh_public_key": ssh_public_key.strip(),
        "admin_user": ADMIN_USER,
        **_provider_keys(provider_cfg, ssh_private_key),
    }
