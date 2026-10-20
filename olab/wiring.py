# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Compute per-host Ansible vars and static routes from a spec and its allocation."""

from __future__ import annotations

from typing import Any

from olab.allocate import Allocation, Node
from olab.spec import Component, Spec, SpecError


def nic_name(provider: str, index: int) -> str:
    """Guest NIC name for NIC `index` (0 is mgmt, then the component's networks in order)."""
    if provider == "proxmox":
        return f"ens{18 + index}"
    # q35 + libvirt put NIC n on pcie root port n+1.
    return f"enp{index + 1}s0"


def _nodes(alloc: Allocation, comp: str) -> list[Node]:
    return [n for n in alloc.nodes if n.component == comp]


def _routed_cidr(comp: Component) -> str | None:
    kind = comp.kind
    if kind.routed_cidr_var is None:
        return None
    return str(comp.vars.get(kind.routed_cidr_var, kind.routed_cidr_default))


def _shared(a: Component, b: Component) -> list[str]:
    return [n for n in a.networks if n in b.networks]


def _core_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    if "opennms_datasource_db_host" in comp.vars:
        return {}
    cands = [
        (other, net)
        for other in spec.components.values()
        if other.kind.name == "postgresql"
        for net in _shared(comp, other)[:1]
    ]
    if len(cands) != 1:
        raise SpecError(
            f"components.{comp.name}",
            f"needs exactly one postgresql component on a shared network, found {len(cands)}",
        )
    other, net = cands[0]
    if other.count != 1:
        raise SpecError(f"components.{other.name}.count", "must be 1 when a core uses it")
    return {"opennms_datasource_db_host": str(_nodes(alloc, other.name)[0].internal[net])}


def _pg_vars(spec: Spec, alloc: Allocation, comp: Component) -> dict[str, Any]:
    nets: list[str] = []
    for other in spec.components.values():
        if other.kind.name == "opennms-core":
            nets += [n for n in _shared(comp, other)[:1] if n not in nets]
    if not nets and comp.networks:
        nets = [comp.networks[0]]
    out: dict[str, Any] = {"postgres_listen_addresses": "*"}
    if nets:
        out["postgres_hba_permissions_v4"] = str(alloc.networks[nets[0]].cidr)
    return out


def _nl6_vars(spec: Spec, alloc: Allocation, comp: Component) -> dict[str, Any]:
    net = None
    for other in spec.components.values():
        if any(r.via == comp.name for r in other.routes):
            shared = _shared(other, comp)
            if shared:
                net = shared[0]
                break
    if net is None and comp.networks:
        net = comp.networks[0]
    if net is None:
        return {}
    return {"nl6_net_interface": nic_name(alloc.provider, 1 + comp.networks.index(net))}


def host_vars(spec: Spec, alloc: Allocation) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for node in alloc.nodes:
        comp = spec.components[node.component]
        v: dict[str, Any] = {comp.kind.version_var: comp.version}
        kind = comp.kind.name
        if kind == "opennms-core":
            v.update(_core_vars(spec, alloc, comp, node))
        elif kind == "postgresql":
            v.update(_pg_vars(spec, alloc, comp))
        elif kind == "nl6":
            v.update(_nl6_vars(spec, alloc, comp))
        v.update(comp.vars)
        out[node.hostname] = v
    return out


def routes(spec: Spec, alloc: Allocation) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for node in alloc.nodes:
        comp = spec.components[node.component]
        rs: list[tuple[str, str]] = []
        for i, r in enumerate(comp.routes):
            via = spec.components[r.via]
            to = r.to or _routed_cidr(via)
            where = f"components.{comp.name}.routes[{i}]"
            if to is None:
                raise SpecError(where, f"{r.via} has no routed network, set `to`")
            shared = _shared(comp, via)
            if not shared:
                msg = f"{comp.name} and {r.via} share no internal network"
                raise SpecError(f"{where}.via", msg)
            hop = _nodes(alloc, r.via)[0].internal[shared[0]]
            rs.append((to, str(hop)))
        out[node.hostname] = rs
    return out
