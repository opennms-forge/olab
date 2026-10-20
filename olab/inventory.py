# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Render the Ansible YAML inventory."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

from olab.allocate import Allocation
from olab.config import ProviderConfig
from olab.spec import Spec
from olab.sshargs import ssh_common_args
from olab.wiring import host_vars


def build_inventory(
    spec: Spec,
    alloc: Allocation,
    provider_cfg: ProviderConfig,
    private_key: Path,
    known_hosts: Path,
) -> dict[str, Any]:
    ssh_args = shlex.join(ssh_common_args(provider_cfg.jump_host, private_key, known_hosts))
    common = {
        "ansible_user": "olab",
        "ansible_ssh_private_key_file": str(private_key),
        "ansible_ssh_common_args": ssh_args,
    }
    hvars = host_vars(spec, alloc)
    hosts: dict[str, dict[str, Any]] = {}
    groups: dict[str, dict[str, dict]] = {"olab_nodes": {"hosts": {}}}
    for node in alloc.nodes:
        group = spec.components[node.component].kind.group
        hosts[node.hostname] = {"ansible_host": str(node.mgmt), **common, **hvars[node.hostname]}
        groups["olab_nodes"]["hosts"][node.hostname] = {}
        groups.setdefault(group, {"hosts": {}})["hosts"][node.hostname] = {}
    for ext in spec.external.values():
        hosts[ext.name] = {
            **common,
            "ansible_host": ext.address,
            "ansible_user": ext.user,
            **ext.vars,
        }
        for g in ext.groups:
            groups.setdefault(g, {"hosts": {}})["hosts"][ext.name] = {}
    return {"all": {"hosts": hosts, "children": groups}}
