# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Render the concrete OpenTofu inputs for a deployment.

The result is written to tofu/olab.auto.tfvars.json. It never holds the API token:
the CLI passes that as TF_VAR_proxmox_api_token.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import quote

from olab.allocate import Allocation
from olab.config import ConfigError, ProviderConfig
from olab.gateway import gateway_boot
from olab.image import BASE_IMAGE
from olab.spec import Component, Outside, Spec, gateway_component
from olab.state import olab_home
from olab.wiring import nic_name, routes

ADMIN_USER = "olab"
# The file render_vars' result is written to, in the deployment's OpenTofu directory.
TFVARS = "olab.auto.tfvars.json"
# How long the vSphere root waits for a DHCP outside NIC to get an address, in minutes.
DHCP_WAIT_MINUTES = 5


def tofu_root(provider: str) -> list[Path]:
    """The .tf files of the provider's OpenTofu root under OLAB_HOME; ConfigError without any."""
    src = olab_home() / "providers" / provider
    files = sorted(src.glob("*.tf"))
    if not files:
        raise ConfigError(f"no OpenTofu root at {src}, check OLAB_HOME")
    return files


def sync_tofu_root(provider: str, dest: Path) -> None:
    """Copy the provider root's .tf files into the deployment. State and .terraform stay."""
    files = tofu_root(provider)
    src = files[0].parent
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copyfile(f, dest / f.name)
    lock = src / ".terraform.lock.hcl"
    if lock.is_file() and not (dest / lock.name).exists():
        shutil.copyfile(lock, dest / lock.name)


def _mac(deployment: str, node_key: str, index: int, provider: str = "kvm") -> str:
    """Stable MAC for a NIC. The guest's netplan matches NICs by it.

    KVM uses the QEMU range 52:54:00. vSphere only accepts manually assigned MACs in
    00:50:56:00:00:00 to 00:50:56:3f:ff:ff, so the first hashed byte is masked to 6 bits.
    """
    digest = hashlib.sha256(f"{deployment}/{node_key}/{index}".encode()).digest()
    if provider == "vmware":
        return "00:50:56:" + ":".join(f"{b:02x}" for b in (digest[0] & 0x3F, *digest[1:3]))
    return "52:54:00:" + ":".join(f"{b:02x}" for b in digest[:3])


def _mgmt_nic(alloc: Allocation, cfg: ProviderConfig, node, comp: Component) -> dict[str, Any]:
    """NIC 0. In a gateway lab it sits on the isolated mgmt network, else on the provider's."""
    if alloc.isolated_mgmt:
        net = alloc.networks["mgmt"]
        name = f"olab-{alloc.deployment}-mgmt"
        gateway = None if comp.outside else str(alloc.gateway_address)
        nic = {
            "address": str(node.mgmt),
            "prefix": net.cidr.prefixlen,
            "gateway": gateway,
            "bridge": cfg.internal_bridge if cfg.name == "proxmox" else None,
            "vlan": net.vlan,
            "libvirt_network": name if cfg.name == "kvm" else None,
        }
        if cfg.name == "vmware":
            nic["portgroup"] = name
    else:
        mgmt = cfg.mgmt
        nic = {
            "address": str(node.mgmt),
            "prefix": mgmt.cidr.prefixlen,
            "gateway": str(mgmt.gateway),
            "bridge": mgmt.bridge,
            "vlan": mgmt.vlan,
            "libvirt_network": mgmt.network,
        }
        if cfg.name == "vmware":
            nic["portgroup"] = mgmt.portgroup
    return {"name": nic_name(cfg.name, 0), "network": "mgmt", **nic}


def _nics(spec: Spec, alloc: Allocation, cfg: ProviderConfig, node) -> list[dict[str, Any]]:
    """NIC 0 is mgmt, then the component's networks in spec order, then outside.

    Only a gateway component has an outside NIC. Its default route leaves there, so its
    mgmt NIC has no gateway.
    """
    comp = spec.components[node.component]
    nics = [_mgmt_nic(alloc, cfg, node, comp)]
    for i, name in enumerate(comp.networks, start=1):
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
        if cfg.name == "vmware":
            nics[-1]["portgroup"] = f"olab-{alloc.deployment}-{name}"
    if comp.outside:
        nics.append(_outside_nic(cfg, comp.outside, len(nics)))
    if gateway_component(spec):
        # Only gateway labs carry the key, so other labs render as before.
        for nic in nics:
            nic.setdefault("dhcp", False)
    if cfg.name in ("kvm", "vmware"):
        # dmacvicar/libvirt 0.9.x drops PCI addresses, so the guest NIC name cannot be
        # pinned by slot, and a vSphere clone gets fresh MACs unless they are set. Both
        # roots match each NIC by MAC in netplan instead.
        for i, nic in enumerate(nics):
            nic["mac"] = _mac(alloc.deployment, node.key, i, cfg.name)
    return nics


def _outside_nic(cfg: ProviderConfig, outside: Outside, index: int) -> dict[str, Any]:
    """The outside NIC from the provider's outside network: DHCP or the spec's address."""
    net = cfg.outside
    iface = outside.interface
    nic = {
        "name": nic_name(cfg.name, index),
        "network": "outside",
        "address": str(iface.ip) if iface else None,
        "prefix": iface.network.prefixlen if iface else None,
        "gateway": str(outside.gateway) if outside.gateway else None,
        "bridge": net.bridge,
        "vlan": net.vlan,
        "libvirt_network": net.network,
        "dhcp": outside.dhcp,
    }
    if cfg.name == "vmware":
        nic["portgroup"] = net.portgroup
    return nic


def _dns(comp: Component, cfg: ProviderConfig) -> list:
    """The outside DNS servers of a gateway node when the spec names any, else mgmt's."""
    if comp.outside and comp.outside.dns:
        return comp.outside.dns
    return cfg.mgmt.dns


def _provider_keys(
    cfg: ProviderConfig, ssh_private_key: Path, pool_dir: str | None, measurement: bool = False
) -> dict[str, Any]:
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
    if cfg.name == "vmware":
        return {
            "vsphere_server": cfg.server,
            "vsphere_user": cfg.user,
            "vsphere_insecure": cfg.insecure,
            "datacenter": cfg.datacenter,
            "cluster": cfg.cluster,
            "datastore": cfg.datastore,
            "folder": cfg.folder,
            "host": cfg.host,
            "template": cfg.template,
            "switch": cfg.switch,
            # vSphere is the one provider that moves a VM on its own; the root reads
            # this to stop DRS and reserve the memory. The other roots have no such key.
            # Only written when set, so an ordinary lab's tfvars is what it always was
            # and the root's own `default = false` covers it.
            **({"measurement": True} if measurement else {}),
        }
    if not pool_dir:
        raise ValueError("pool_dir is required for kvm")
    return {
        "libvirt_uri": _libvirt_uri(cfg.uri, ssh_private_key),
        "storage_pool": cfg.storage_pool,
        # The provider reports backing_store.path as absolute, so a pool-relative name
        # makes `tofu apply` fail with an inconsistent result.
        "base_volume": f"{pool_dir.rstrip('/')}/{BASE_IMAGE.name}.qcow2",
    }


def _libvirt_uri(uri: str, ssh_private_key: Path) -> str:
    """The config URI plus the key file and host-key policy, for a container without ssh-agent.

    known_hosts_verify=ignore skips host-key checks. dmacvicar/libvirt 0.9.9 parses only
    `ignore` for this parameter. Its SSH library can accept new keys and reject changed ones,
    but the provider does not expose that, so trust-on-first-use is not available yet.
    Without `ignore` the first connect from a fresh container fails on the unknown host.
    """
    key = quote(str(Path(ssh_private_key).expanduser().resolve()))
    sep = "&" if "?" in uri else "?"
    return f"{uri}{sep}keyfile={key}&known_hosts_verify=ignore"


def render_vars(
    spec: Spec,
    alloc: Allocation,
    provider_cfg: ProviderConfig,
    ssh_public_key: str,
    *,
    ssh_private_key: Path,
    pool_dir: str | None = None,
) -> dict[str, Any]:
    """Return the tfvars for this deployment.

    `ssh_public_key` is the key text authorized on every node.
    `ssh_private_key` is the path of the user's private key (config `ssh_private_key`).
    On Proxmox the provider uploads snippets over SSH with it; tofu runs without an agent.
    It is rendered as an absolute path, because the container mounts it at the same path.
    `pool_dir` (kvm only) is the directory of the storage pool, for the base image path.
    """
    node_routes = routes(spec, alloc)
    gateway = gateway_component(spec) is not None
    nodes = {}
    for node in alloc.nodes:
        comp = spec.components[node.component]
        nodes[node.key] = {
            "hostname": node.hostname,
            "memory_mib": comp.size.memory_mib,
            "vcpu": comp.size.vcpu,
            "disk_gb": comp.size.disk_gb
            if comp.size.disk_gb is not None
            else comp.kind.default_disk_gb,
            "vm_id": node.vm_id,
            "nics": _nics(spec, alloc, provider_cfg, node),
            "routes": [{"to": to, "via": via} for to, via in node_routes[node.hostname]],
            "dns": [str(d) for d in _dns(comp, provider_cfg)],
        }
        if node.numa is not None:
            nodes[node.key]["numa"] = {"host_node": node.numa.host_node, "cpus": node.numa.cpus}
        if gateway:
            nodes[node.key]["outside_dhcp"] = bool(comp.outside and comp.outside.dhcp)
            if comp.outside:
                nodes[node.key]["gateway_boot"] = gateway_boot(alloc, provider_cfg.name)
            else:
                nodes[node.key]["dns"] = [str(alloc.gateway_address)]
    out = {
        "deployment": alloc.deployment,
        "nodes": nodes,
        "networks": {n.name: {"cidr": str(n.cidr)} for n in alloc.networks.values()},
        "ssh_public_key": ssh_public_key.strip(),
        "admin_user": ADMIN_USER,
        **_provider_keys(provider_cfg, ssh_private_key, pool_dir, spec.measurement),
    }
    if gateway and provider_cfg.name == "vmware":
        out["outside_portgroup"] = provider_cfg.outside.portgroup if provider_cfg.outside else None
    return out
