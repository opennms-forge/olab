# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Allocate mgmt addresses, internal networks, VM ids and VLANs for a deployment."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Collection
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
from itertools import islice
from pathlib import Path

from olab.config import ProviderConfig
from olab.spec import Spec, gateway_component

FILE = "allocation.json"
FIRST_HOST = 10
# Compose labs share one engine, each publishing its ports in its own block of the host's.
PORT_BLOCK_START = 18000
PORT_BLOCK_SIZE = 100
PORT_BLOCKS = 10


class AllocationError(Exception):
    """The deployment cannot be allocated."""


@dataclass(frozen=True)
class Network:
    name: str
    cidr: IPv4Network
    vlan: int | None = None


@dataclass(frozen=True)
class Placement:
    """The host NUMA node a VM is pinned to and that node's CPU set."""

    host_node: int
    cpus: str


@dataclass(frozen=True)
class Node:
    """One VM.

    `index` is the per-component ordinal (0 when count==1, else NN), not the host offset.
    """

    key: str
    hostname: str
    component: str
    index: int
    # None on compose: containers have no management network.
    mgmt: IPv4Address | None
    internal: dict[str, IPv4Address] = field(default_factory=dict)
    vm_id: int | None = None
    vcpu: int = 0
    memory_mib: int = 0
    numa: Placement | None = None


@dataclass(frozen=True)
class Allocation:
    provider: str
    deployment: str
    nodes: list[Node]
    networks: dict[str, Network]
    # The lab declared `measurement: true`: the hypervisor must not move it or
    # reclaim from it. Recorded so a re-run cannot change it underneath the lab.
    measurement: bool = False
    # The first of the lab's PORT_BLOCK_SIZE host ports. None on VM providers.
    port_base: int | None = None

    @property
    def isolated_mgmt(self) -> bool:
        return "mgmt" in self.networks

    @property
    def gateway_address(self) -> IPv4Address | None:
        """The mgmt address of the gateway node, None in a routed lab."""
        if not self.isolated_mgmt:
            return None
        return _gateway_mgmt(self.networks["mgmt"].cidr)

    def to_json(self) -> dict:
        return {
            "provider": self.provider,
            "deployment": self.deployment,
            "measurement": self.measurement,
            "port_base": self.port_base,
            "networks": {
                n.name: {"cidr": str(n.cidr), "vlan": n.vlan} for n in self.networks.values()
            },
            "nodes": [
                {
                    "key": n.key,
                    "hostname": n.hostname,
                    "component": n.component,
                    "index": n.index,
                    "mgmt": str(n.mgmt) if n.mgmt is not None else None,
                    "internal": {k: str(v) for k, v in n.internal.items()},
                    "vm_id": n.vm_id,
                    "vcpu": n.vcpu,
                    "memory_mib": n.memory_mib,
                    "numa": (
                        {"host_node": n.numa.host_node, "cpus": n.numa.cpus}
                        if n.numa is not None
                        else None
                    ),
                }
                for n in self.nodes
            ],
        }

    @classmethod
    def from_json(cls, data: dict) -> Allocation:
        return cls(
            provider=data["provider"],
            deployment=data["deployment"],
            measurement=data.get("measurement", False),
            port_base=data.get("port_base"),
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
                    mgmt=IPv4Address(n["mgmt"]) if n["mgmt"] is not None else None,
                    internal={k: IPv4Address(v) for k, v in n["internal"].items()},
                    vm_id=n["vm_id"],
                    vcpu=n.get("vcpu", 0),
                    memory_mib=n.get("memory_mib", 0),
                    numa=(
                        Placement(n["numa"]["host_node"], n["numa"]["cpus"])
                        if n.get("numa") is not None
                        else None
                    ),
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


def _gateway_mgmt(cidr: IPv4Network) -> IPv4Address:
    """The gateway's address on a lab's isolated mgmt network."""
    return cidr.network_address + 1


def used(state_root: Path, exclude: str) -> set[tuple[str, str, object]]:
    """Return what sibling deployments hold, as (provider, kind, value).

    kind is "mgmt" (IPv4Address), "mgmt_net" (IPv4Network, a gateway lab's isolated mgmt),
    "vm_id" (int) or "vlan" (int).
    A compose lab holds "subnet" (IPv4Network) and "port_base" (int) instead.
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
        if alloc.isolated_mgmt:
            out.add((alloc.provider, "mgmt_net", alloc.networks["mgmt"].cidr))
        if alloc.port_base is not None:
            out.add((alloc.provider, "port_base", alloc.port_base))
        if alloc.provider == "compose":
            out.update((alloc.provider, "subnet", net.cidr) for net in alloc.networks.values())
        for n in alloc.nodes:
            if n.mgmt is not None and not alloc.isolated_mgmt:
                out.add((alloc.provider, "mgmt", n.mgmt))
            if n.vm_id is not None:
                out.add((alloc.provider, "vm_id", n.vm_id))
        for net in alloc.networks.values():
            if net.vlan is not None:
                out.add((alloc.provider, "vlan", net.vlan))
    return out


def node_load(state_root: Path, exclude: str, provider: str) -> dict[int, tuple[int, int]]:
    """Return the (vCPU, memory MiB) that sibling deployments pin to each host NUMA node."""
    out: dict[int, tuple[int, int]] = {}
    base = Path(state_root) / "deployments"
    if not base.is_dir():
        return out
    for d in sorted(base.iterdir()):
        if d.name == exclude or not d.is_dir():
            continue
        alloc = _load(d / FILE)
        if alloc is None or alloc.provider != provider:
            continue
        for n in alloc.nodes:
            if n.numa is not None:
                cpu, mem = out.get(n.numa.host_node, (0, 0))
                out[n.numa.host_node] = (cpu + n.vcpu, mem + n.memory_mib)
    return out


def _check_fit(spec: Spec, cfg: ProviderConfig) -> None:
    """Refuse a VM that cannot fit the largest host NUMA node."""
    if cfg.numa is None:
        return
    max_cpus = max(n.cpu_count for n in cfg.numa)
    max_mem = max(n.memory_mib for n in cfg.numa)
    for comp in spec.components.values():
        size = comp.size
        if size.vcpu > max_cpus or size.memory_mib > max_mem:
            raise AllocationError(
                f"components.{comp.name}.resources: {size.vcpu} vCPUs and "
                f"{size.memory_mib // 1024} GiB do not fit one NUMA node of "
                f"providers.{cfg.name}.numa (largest node: {max_cpus} CPUs, "
                f"{max_mem // 1024} GiB); shrink the resources or remove providers.{cfg.name}.numa"
            )


def _place(
    spec: Spec, planned: list, cfg: ProviderConfig, load: dict[int, tuple[int, int]]
) -> list[Placement | None]:
    """Spread the planned VMs over the host NUMA nodes, memory fit, then most free vCPU first."""
    if cfg.numa is None:
        return [None] * len(planned)
    free = {
        i: (node.cpu_count - load.get(i, (0, 0))[0], node.memory_mib - load.get(i, (0, 0))[1])
        for i, node in enumerate(cfg.numa)
    }
    out: list[Placement | None] = []
    for _, comp_name, _ in planned:
        size = spec.components[comp_name].size
        # Memory fit comes first: with bind/strict policies a VM whose memory does not
        # fit its node is OOM-killed or fails to allocate, while CPU over-commit only costs time.
        i = max(
            free,
            key=lambda k: (free[k][1] >= size.memory_mib, free[k][0], free[k][1], -k),
        )
        free[i] = (free[i][0] - size.vcpu, free[i][1] - size.memory_mib)
        out.append(Placement(i, cfg.numa[i].cpus))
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


def _planned_networks(spec: Spec) -> list[str]:
    """The networks to allocate: a gateway lab gets an isolated mgmt network first."""
    return ["mgmt", *spec.networks] if gateway_component(spec) else list(spec.networks)


def _matches(existing: Allocation, spec: Spec, planned) -> bool:
    if [n.key for n in existing.nodes] != [k for k, _, _ in planned]:
        return False
    if list(existing.networks) != _planned_networks(spec):
        return False
    return all(list(n.internal) == spec.components[n.component].networks for n in existing.nodes)


def _internal_subnets(
    cfg: ProviderConfig,
    need: int,
    mgmt_taken: set[IPv4Network] | None = None,
    subnets_taken: set[IPv4Network] = frozenset(),
) -> list[IPv4Network]:
    """Return `need` /24s of the internal block, refusing any that clash with mgmt.

    A routed lab (`mgmt_taken` is None) gets the first `need` /24s that overlap none of
    `subnets_taken`.
    A gateway lab gets as its first /24 an isolated mgmt network no sibling uses,
    then the first /24s other than that one.
    """
    path = f"providers.{cfg.name}.internal.cidr"
    block = cfg.internal_cidr
    if mgmt_taken is None:
        free = (
            n for n in block.subnets(new_prefix=24) if not any(n.overlaps(t) for t in subnets_taken)
        )
        subnets = list(islice(free, need))
    else:
        mgmt = next((n for n in block.subnets(new_prefix=24) if n not in mgmt_taken), None)
        if mgmt is None:
            raise AllocationError(
                f"{path}: every /24 of {block} is the mgmt network of another gateway lab, "
                f"widen it in the config"
            )
        rest = (n for n in block.subnets(new_prefix=24) if n != mgmt)
        subnets = [mgmt, *islice(rest, need - 1)]
    if len(subnets) < need:
        raise AllocationError(
            f"{path}: {block} has {len(subnets)} free /24 networks, the lab needs {need}, "
            "widen it in the config"
        )
    for net in subnets if cfg.mgmt is not None else ():
        if net.overlaps(cfg.mgmt.cidr):
            raise AllocationError(
                f"{path}: {net} overlaps mgmt {cfg.mgmt.cidr}, pick another block"
            )
        for dns in cfg.mgmt.dns:
            if dns in net:
                raise AllocationError(f"{path}: {net} holds mgmt DNS {dns}, pick another block")
    return subnets


def _reuse(spec: Spec, cfg: ProviderConfig, path: Path, planned) -> Allocation | None:
    """The stored allocation when the spec still matches it, None when there is none.

    Raises AllocationError when one is stored that the spec cannot reuse.
    """
    existing = _load(path)
    if existing is None:
        return None
    if existing.provider != cfg.name:
        raise AllocationError(
            f"deployment {spec.name} exists on provider {existing.provider}; "
            f"run `olab down {spec.name}` first"
        )
    # A second `olab up` re-applies tofu and re-runs the playbooks. Under a lab
    # that is being measured that changes the thing being measured, so it is
    # refused whatever else changed: the mark added, the mark dropped, or the
    # provider's `host` edited, each of which would move or restart the VMs.
    if existing.measurement or spec.measurement:
        raise AllocationError(
            f"deployment {spec.name} is a measurement and has state from an "
            f"earlier `olab up`; run `olab down {spec.name}` first"
        )
    if not _matches(existing, spec, planned):
        raise AllocationError(
            f"deployment {spec.name} exists with a different shape; "
            f"run `olab down {spec.name}` first"
        )
    if existing.nodes[0].numa is not None and cfg.numa is None:
        raise AllocationError(
            f"deployment {spec.name} is pinned to NUMA nodes; "
            f"restore providers.{cfg.name}.numa "
            f"or run `olab down {spec.name}`"
        )
    if existing.nodes[0].numa is None and cfg.numa is not None:
        raise AllocationError(
            f"deployment {spec.name} was created without NUMA placement; "
            f"run `olab down {spec.name}` and `olab up` to pin it"
        )
    return existing


def _check_count(planned) -> None:
    if len(planned) > 254 - FIRST_HOST + 1:
        raise AllocationError(f"{len(planned)} nodes do not fit a /24 internal network")


def _build(
    spec: Spec,
    pname: str,
    planned,
    networks: dict[str, Network],
    mgmt: list[IPv4Address | None],
    vm_ids: list[int | None],
    placements: list[Placement | None],
    port_base: int | None = None,
) -> Allocation:
    """The allocation of the planned nodes; the lists run in plan order."""
    nodes = []
    for i, (key, comp_name, index) in enumerate(planned):
        comp = spec.components[comp_name]
        nodes.append(
            Node(
                key=key,
                hostname=f"{spec.name}-{key}",
                component=comp_name,
                index=index,
                mgmt=mgmt[i],
                internal={
                    net: networks[net].cidr.network_address + FIRST_HOST + i
                    for net in comp.networks
                },
                vm_id=vm_ids[i],
                vcpu=comp.size.vcpu,
                memory_mib=comp.size.memory_mib,
                numa=placements[i],
            )
        )
    return Allocation(pname, spec.name, nodes, networks, spec.measurement, port_base)


def allocate(spec: Spec, provider_cfg: ProviderConfig, state_root: Path) -> Allocation:
    """Return a VM lab's allocation, the stored one when the spec still matches it."""
    path = _path(state_root, spec.name)
    planned = _expand(spec)
    _check_fit(spec, provider_cfg)
    if (existing := _reuse(spec, provider_cfg, path, planned)) is not None:
        return existing
    _check_count(planned)

    pname = provider_cfg.name
    net_names = _planned_networks(spec)
    isolated = "mgmt" in net_names
    taken = used(state_root, spec.name)
    # known_hosts and the ssh ControlPath are shared by all providers, so block all providers.
    mgmt_nets = {v for _, k, v in taken if k == "mgmt_net"} if isolated else None
    subnets = _internal_subnets(provider_cfg, len(net_names), mgmt_nets)
    # Mgmt ranges may overlap across providers on one physical VLAN, so block all providers.
    mgmt_taken = {v for _, k, v in taken if k == "mgmt"}
    mgmt = provider_cfg.mgmt
    addrs: list[IPv4Address] = []
    if not isolated:
        addrs = _take(
            _addresses(mgmt.range_start, mgmt.range_end),
            mgmt_taken,
            len(planned),
            f"providers.{pname}.mgmt.range",
            "management addresses",
        )

    vm_ids: list[int | None] = [None] * len(planned)
    vlans: list[int | None] = [None] * len(net_names)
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
            len(net_names),
            f"providers.{pname}.internal.vlan_range",
            "VLAN ids",
        )

    placements = _place(spec, planned, provider_cfg, node_load(state_root, spec.name, pname))
    networks = {name: Network(name, subnets[k], vlans[k]) for k, name in enumerate(net_names)}
    node_mgmt: list[IPv4Address | None] = []
    for i, (_, comp_name, _) in enumerate(planned):
        if not isolated:
            node_mgmt.append(addrs[i])
        elif spec.components[comp_name].kind.name == "gateway":
            node_mgmt.append(_gateway_mgmt(networks["mgmt"].cidr))
        else:
            node_mgmt.append(networks["mgmt"].cidr.network_address + FIRST_HOST + i)
    alloc = _build(spec, pname, planned, networks, node_mgmt, vm_ids, placements)
    _write(path, alloc)
    return alloc


def allocate_compose(
    spec: Spec,
    provider_cfg: ProviderConfig,
    state_root: Path,
    avoid_subnets: Collection[IPv4Network] = (),
) -> Allocation:
    """Return a compose lab's allocation, the stored one when the spec still matches it.

    A compose lab gets internal subnets and a block of host ports, and no mgmt
    addresses, VM ids or VLANs. A new one takes no /24 that overlaps one of
    `avoid_subnets`, the networks already on the engine, or another compose lab's.
    """
    path = _path(state_root, spec.name)
    planned = _expand(spec)
    if (existing := _reuse(spec, provider_cfg, path, planned)) is not None:
        return existing
    _check_count(planned)

    net_names = list(spec.networks)
    taken = used(state_root, spec.name)
    # The engine refuses overlapping subnets.
    engine_taken = {v for _, k, v in taken if k == "subnet"} | set(avoid_subnets)
    subnets = _internal_subnets(provider_cfg, len(net_names), None, engine_taken)
    held = {v for _, k, v in taken if k == "port_base"}
    blocks = range(
        PORT_BLOCK_START, PORT_BLOCK_START + PORT_BLOCKS * PORT_BLOCK_SIZE, PORT_BLOCK_SIZE
    )
    port_base = next((b for b in blocks if b not in held), None)
    if port_base is None:
        end = PORT_BLOCK_START + PORT_BLOCKS * PORT_BLOCK_SIZE - 1
        raise AllocationError(
            f"all {PORT_BLOCKS} port blocks {PORT_BLOCK_START}-{end} are taken, "
            f"run `olab down` on a compose lab"
        )
    networks = {name: Network(name, subnets[k], None) for k, name in enumerate(net_names)}
    nothing: list = [None] * len(planned)
    alloc = _build(spec, provider_cfg.name, planned, networks, nothing, nothing, nothing, port_base)
    _write(path, alloc)
    return alloc


def allocate_bundle(spec: Spec, block: IPv4Network) -> Allocation:
    """Addresses for a Compose project that leaves olab: the first /24s of `block`.

    Reads and writes no state, so the same spec always gets the same addresses, and
    nothing keeps two projects from the same block apart. It has no `port_base`.
    """
    planned = _expand(spec)
    subnets = block.subnets(new_prefix=24)
    networks = {name: Network(name, next(subnets), None) for name in spec.networks}
    nothing: list = [None] * len(planned)
    return _build(spec, "compose", planned, networks, nothing, nothing, nothing)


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
