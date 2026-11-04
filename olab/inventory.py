# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Render the Ansible YAML inventory."""

from __future__ import annotations

import shlex
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any

from olab.allocate import Allocation
from olab.config import ProviderConfig
from olab.spec import Spec, gateway_component, monitoring_component
from olab.sshargs import ssh_common_args, ssh_direct_args
from olab.tofu import ADMIN_USER
from olab.wiring import host_vars


def lab_jump_host(pcfg: ProviderConfig, outside: IPv4Address | None) -> str:
    """Return the jump host for the lab's VMs: the gateway when it has an outside address."""
    return f"{ADMIN_USER}@{outside}" if outside else pcfg.jump_host


def build_inventory(
    spec: Spec,
    alloc: Allocation,
    provider_cfg: ProviderConfig,
    private_key: Path,
    known_hosts: Path,
    outside: IPv4Address | None = None,
) -> dict[str, Any]:
    def common(jump_host: str | None) -> dict[str, str]:
        if jump_host is None:
            args = ssh_direct_args(private_key, known_hosts)
        else:
            args = ssh_common_args(jump_host, private_key, known_hosts)
        return {
            "ansible_user": ADMIN_USER,
            "ansible_ssh_private_key_file": str(private_key),
            "ansible_ssh_common_args": shlex.join(args),
        }

    lab = common(lab_jump_host(provider_cfg, outside))
    gateway = gateway_component(spec) if outside else None
    hvars = host_vars(spec, alloc)
    hosts: dict[str, dict[str, Any]] = {}
    groups: dict[str, dict[str, dict]] = {"olab_nodes": {"hosts": {}}}
    if monitoring_component(spec) is not None:
        groups["monitored"] = {"hosts": {}}
    for node in alloc.nodes:
        group = spec.components[node.component].kind.group
        if gateway is not None and node.component == gateway.name:
            conn = {"ansible_host": str(outside), **common(None)}
        else:
            conn = {"ansible_host": str(node.mgmt), **lab}
        hosts[node.hostname] = {**conn, **hvars[node.hostname]}
        groups["olab_nodes"]["hosts"][node.hostname] = {}
        if "monitored" in groups:
            groups["monitored"]["hosts"][node.hostname] = {}
        groups.setdefault(group, {"hosts": {}})["hosts"][node.hostname] = {}
    for ext in spec.external.values():
        hosts[ext.name] = {
            **common(provider_cfg.jump_host),
            "ansible_host": ext.address,
            "ansible_user": ext.user,
            **ext.vars,
        }
        for g in ext.groups:
            groups.setdefault(g, {"hosts": {}})["hosts"][ext.name] = {}
    return {"all": {"hosts": hosts, "children": groups}}
