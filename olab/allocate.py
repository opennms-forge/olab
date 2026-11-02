# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Allocate mgmt addresses, internal networks, VM ids and VLANs for a deployment."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
from itertools import islice
from pathlib import Path

from olab.config import ProviderConfig
from olab.spec import Spec

FILE = "allocation.json"
FIRST_HOST = 10


class AllocationError(Exception):
    """The deployment cannot be allocated."""


@dataclass(frozen=True)
class Network:
    name: str
    cidr: IPv4Network
    vlan: int | None = None


@dataclass(frozen=True)
class Node:
    """One VM.

    `index` is the per-component ordinal (0 when count==1, else NN), not the host offset.
    """

    key: str
    hostname: str
    component: str
    index: int
    mgmt: IPv4Address
    internal: dict[str, IPv4Address] = field(default_factory=dict)
    vm_id: int | None = None


@dataclass(frozen=True)
class Allocation:
    provider: str
    deployment: str
    nodes: list[Node]
    networks: dict[str, Network]

    def to_json(self) -> dict:
        return {
            "provider": self.provider,
            "deployment": self.deployment,
            "networks": {
                n.name: {"cidr": str(n.cidr), "vlan": n.vlan} for n in self.networks.values()
            },
            "nodes": [
                {
                    "key": n.key,
                    "hostname": n.hostname,
                    "component": n.component,
                    "index": n.index,
                    "mgmt": str(n.mgmt),
                    "internal": {k: str(v) for k, v in n.internal.items()},
                    "vm_id": n.vm_id,
                }
                for n in self.nodes
            ],
        }

    @classmethod
    def from_json(cls, data: dict) -> Allocation:
        return cls(
            provider=data["provider"],
            deployment=data["deployment"],
            networks={
                name: Network(name, IPv4Network(v["cidr"]), v["vlan"])
                for name, v in data["networks"].items()
            },
            nodes=[
                Node(
                    key=n["key"],
                    hostname=n["hostname"],
                    component=n["component"],
                    index=n["index"],
                    mgmt=IPv4Address(n["mgmt"]),
                    internal={k: IPv4Address(v) for k, v in n["internal"].items()},
                    vm_id=n["vm_id"],
                )
                for n in data["nodes"]
            ],
        )


def _path(state_root: Path, name: str) -> Path:
    return Path(state_root) / "deployments" / name / FILE


def _load(path: Path) -> Allocation | None:
    try:
        return Allocation.from_json(json.loads(path.read_text()))
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError) as e:
        raise AllocationError(f"{path}: unreadable allocation, fix or remove it") from e


def used(state_root: Path, exclude: str) -> set[tuple[str, str, object]]:
    """Return what sibling deployments hold, as (provider, kind, value).

    kind is "mgmt" (IPv4Address), "vm_id" (int) or "vlan" (int).
    """
    out: set[tuple[str, str, object]] = set()
    base = Path(state_root) / "deployments"
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir()):
        if d.name == exclude or not d.is_dir():
            continue
        alloc = _load(d / FILE)
        if alloc is None:
            continue
        for n in alloc.nodes:
            out.add((alloc.provider, "mgmt", n.mgmt))
            if n.vm_id is not None:
                out.add((alloc.provider, "vm_id", n.vm_id))
        for net in alloc.networks.values():
            if net.vlan is not None:
                out.add((alloc.provider, "vlan", net.vlan))
    return out


def _take(candidates, taken: set, need: int, path: str, what: str) -> list:
    got = []
    for c in candidates:
        if c in taken:
            continue
        got.append(c)
        if len(got) == need:
            return got
    raise AllocationError(
        f"{path}: need {need} {what}, only {len(got)} free, widen the range in the config"
    )


def _addresses(start: IPv4Address, end: IPv4Address):
    cur = int(start)
    while cur <= int(end):
        yield IPv4Address(cur)
        cur += 1


def _expand(spec: Spec) -> list[tuple[str, str, int]]:
    out = []
    for comp in spec.components.values():
        for i in range(comp.count):
            key = comp.name if comp.count == 1 else f"{comp.name}-{i + 1:02d}"
            out.append((key, comp.name, i + 1 if comp.count > 1 else 0))
    return out


def _matches(existing: Allocation, spec: Spec, planned) -> bool:
    if [n.key for n in existing.nodes] != [k for k, _, _ in planned]:
        return False
    if list(existing.networks) != spec.networks:
        return False
    return all(list(n.internal) == spec.components[n.component].networks for n in existing.nodes)


def _internal_subnets(cfg: ProviderConfig, need: int) -> list[IPv4Network]:
    """Return the first `need` /24s of the internal block, refusing any that clash with mgmt."""
    path = f"providers.{cfg.name}.internal.cidr"
    block = cfg.internal_cidr
    subnets = list(islice(block.subnets(new_prefix=24), need))
    if len(subnets) < need:
        raise AllocationError(
            f"{path}: need {need} /24 networks, {block} has {len(subnets)}, widen it in the config"
        )
    for net in subnets:
        if net.overlaps(cfg.mgmt.cidr):
            raise AllocationError(
                f"{path}: {net} overlaps mgmt {cfg.mgmt.cidr}, pick another block"
            )
        for dns in cfg.mgmt.dns:
            if dns in net:
                raise AllocationError(f"{path}: {net} holds mgmt DNS {dns}, pick another block")
    return subnets


def allocate(spec: Spec, provider_cfg: ProviderConfig, state_root: Path) -> Allocation:
    path = _path(state_root, spec.name)
    planned = _expand(spec)
    existing = _load(path)
    if existing is not None:
        if existing.provider != provider_cfg.name:
            raise AllocationError(
                f"deployment {spec.name} exists on provider {existing.provider}; "
                f"run `olab down {spec.name}` first"
            )
        if _matches(existing, spec, planned):
            return existing
        raise AllocationError(
            f"deployment {spec.name} exists with a different shape; "
            f"run `olab down {spec.name}` first"
        )

    if len(planned) > 254 - FIRST_HOST + 1:
        raise AllocationError(f"{len(planned)} nodes do not fit a /24 internal network")

    pname = provider_cfg.name
    subnets = _internal_subnets(provider_cfg, len(spec.networks))
    taken = used(state_root, spec.name)
    # Mgmt ranges may overlap across providers on one physical VLAN, so block all providers.
    mgmt_taken = {v for _, k, v in taken if k == "mgmt"}
    mgmt = provider_cfg.mgmt
    addrs = _take(
        _addresses(mgmt.range_start, mgmt.range_end),
        mgmt_taken,
        len(planned),
        f"providers.{pname}.mgmt.range",
        "management addresses",
    )

    vm_ids: list[int | None] = [None] * len(planned)
    vlans: list[int | None] = [None] * len(spec.networks)
    if provider_cfg.vm_id_range is not None:
        lo, hi = provider_cfg.vm_id_range
        vm_ids = _take(
            range(lo, hi + 1),
            {v for p, k, v in taken if p == pname and k == "vm_id"},
            len(planned),
            f"providers.{pname}.vm_id_range",
            "VM ids",
        )
    if provider_cfg.vlan_range is not None:
        lo, hi = provider_cfg.vlan_range
        vlans = _take(
            range(lo, hi + 1),
            {v for p, k, v in taken if p == pname and k == "vlan"},
            len(spec.networks),
            f"providers.{pname}.internal.vlan_range",
            "VLAN ids",
        )

    networks = {name: Network(name, subnets[k], vlans[k]) for k, name in enumerate(spec.networks)}
    nodes = []
    for i, (key, comp_name, index) in enumerate(planned):
        comp = spec.components[comp_name]
        nodes.append(
            Node(
                key=key,
                hostname=f"{spec.name}-{key}",
                component=comp_name,
                index=index,
                mgmt=addrs[i],
                internal={
                    net: networks[net].cidr.network_address + FIRST_HOST + i
                    for net in comp.networks
                },
                vm_id=vm_ids[i],
            )
        )
    alloc = Allocation(pname, spec.name, nodes, networks)
    _write(path, alloc)
    return alloc


def _write(path: Path, alloc: Allocation) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".allocation-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(alloc.to_json(), f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def release(name: str, state_root: Path) -> None:
    _path(state_root, name).unlink(missing_ok=True)
