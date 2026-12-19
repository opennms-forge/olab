# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Load and validate a deployment spec."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

# olab requires Python >= 3.13, so the Python 3.7 compatibility rule does not apply.
# nosemgrep: python.lang.compatibility.python37.python37-compatibility-importlib2
from importlib import resources
from ipaddress import IPv4Address, IPv4Interface, ip_interface, ip_network
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from olab.kinds import KINDS, SEGMENTS, Kind
from olab.sizes import ResourceError, Size, format1_resources, parse_resources


class SpecError(Exception):
    """A spec problem. `path` is the location in the spec, e.g. components.core.resources.memory."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(path, message)
        self.path = path
        self.message = message

    def __str__(self) -> str:
        return f"{self.path or '<spec>'}: {self.message}"


@dataclass
class Route:
    via: str
    to: str | None = None


@dataclass
class External:
    name: str
    address: str
    user: str
    groups: list[str] = field(default_factory=list)
    vars: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Outside:
    """The gateway VM's outside NIC: "dhcp" or a fixed address with its gateway."""

    address: str
    gateway: IPv4Address | None = None
    dns: list[IPv4Address] = field(default_factory=list)

    @property
    def dhcp(self) -> bool:
        return self.address == "dhcp"

    @property
    def interface(self) -> IPv4Interface | None:
        return None if self.dhcp else IPv4Interface(self.address)


@dataclass
class Component:
    name: str
    kind: Kind
    version: str
    size: Size
    count: int = 1
    networks: list[str] = field(default_factory=list)
    routes: list[Route] = field(default_factory=list)
    vars: dict[str, Any] = field(default_factory=dict)
    # Resolved peers by role (database, broker, flows, timeseries, core, clients, profiles,
    # prometheus):
    # the peer's instance name and the network this component reaches it on.
    peers: dict[str, tuple[str, str]] = field(default_factory=dict)
    outside: Outside | None = None
    profiling: bool = True


@dataclass
class Spec:
    name: str
    description: str
    components: dict[str, Component]
    external: dict[str, External]
    post_deploy: list[Path]
    networks: list[str]
    # The hypervisor must not move this lab or reclaim from it while it runs.
    # Each provider decides what that means; `olab up` refuses when it cannot.
    measurement: bool = False

    def memory_mib(self) -> int:
        """What the lab's VMs add up to. A measurement lab reserves this on one host."""
        return sum(c.count * c.size.memory_mib for c in self.components.values())


def monitoring_component(spec: Spec) -> Component | None:
    return next((c for c in spec.components.values() if c.kind.name == "monitoring"), None)


def gateway_component(spec: Spec) -> Component | None:
    return next((c for c in spec.components.values() if c.kind.name == "gateway"), None)


def check_provider(spec: Spec, provider: str) -> None:
    """Raise SpecError at the kind of the first component that `provider` does not run."""
    for comp in spec.components.values():
        if provider not in comp.kind.providers:
            instead = comp.kind.instead
            cure = (
                f"use the {instead} kind, which runs it there"
                if instead and provider in KINDS[instead].providers
                else f"use one of {sorted(k for k, v in KINDS.items() if provider in v.providers)}"
            )
            raise SpecError(
                f"components.{comp.name}.kind",
                f"{comp.kind.name!r} is not available on the {provider} provider, {cure}",
            )


def _fmt_path(parts) -> str:
    out = ""
    for p in parts:
        if isinstance(p, int):
            out += f"[{p}]"
        else:
            out += f".{p}" if out else str(p)
    return out


def _schema() -> dict:
    text = resources.files("olab").joinpath("schema", "spec-v2.json").read_text()
    return json.loads(text)


def _reject_size_strings(data: Any) -> None:
    """Refuse format 1 `size` strings, naming the `resources` block that replaces each one.

    A format 1 spec lists every component's replacement. A format 2 spec that still has a
    `size` names the first one. Runs before the schema, so `data` may have any shape.
    """
    if not isinstance(data, dict) or data.get("olab") not in (1, 2):
        return
    components = data.get("components")
    sizes = [
        (name, raw["size"])
        for name, raw in (components.items() if isinstance(components, dict) else ())
        if isinstance(raw, dict) and "size" in raw
    ]
    if data["olab"] == 1:
        lines = ["format 1 is no longer read, set `olab: 2` and replace each size:"]
        for name, old in sizes:
            block = _replacement(old)
            lines.append(
                f"  components.{name}.size: {old} becomes resources: {block}"
                if block
                else f"  components.{name}.size: {old!r} is not a format 1 size, "
                "write a resources block"
            )
        raise SpecError("olab", "\n".join(lines))
    if sizes:
        name, old = sizes[0]
        block = _replacement(old)
        raise SpecError(
            f"components.{name}.size",
            f"was replaced by resources: {block}"
            if block
            else "was replaced by resources, see the components reference",
        )


def _replacement(size: object) -> str | None:
    """The `resources` block for a format 1 size name, or None when `size` is not one."""
    try:
        return format1_resources(size)
    except (TypeError, ValueError):
        return None


def _check_shape(data: Any) -> None:
    if not isinstance(data, dict):
        raise SpecError("", "the spec must be a mapping at the top level")
    validator = Draft202012Validator(_schema())
    errors = sorted(validator.iter_errors(data), key=lambda e: [str(p) for p in e.absolute_path])
    if not errors:
        return
    err = errors[0]
    parts = list(err.absolute_path)
    if err.validator == "required":
        missing = [k for k in err.validator_value if k not in err.instance]
        parts.append(missing[0])
        raise SpecError(_fmt_path(parts), "is required")
    if err.validator == "additionalProperties":
        extra = sorted(set(err.instance) - set(err.schema.get("properties", {})))
        if extra:
            parts.append(extra[0])
            if parts[-2:-1] == ["resources"] and extra[0] in ("requests", "limits"):
                raise SpecError(
                    _fmt_path(parts),
                    "is not a known key, a VM has one fixed allocation: "
                    "set cpu and memory directly under resources",
                )
            raise SpecError(_fmt_path(parts), "is not a known key")
    if err.validator == "propertyNames":
        raise SpecError(_fmt_path(parts), err.message)
    if err.validator == "enum" and parts and parts[-2:-1] == ["networks"]:
        raise SpecError(
            _fmt_path(parts), f"unknown network {err.instance!r}, use one of {list(SEGMENTS)}"
        )
    raise SpecError(_fmt_path(parts), err.message)


def _shared(a: Component, b: Component) -> list[str]:
    return [n for n in a.networks if n in b.networks]


def routed_cidr(comp: Component) -> str | None:
    """CIDR a routing component forwards to, or None if its kind does not route."""
    kind = comp.kind
    if kind.routed_cidr_var is None:
        return None
    return str(comp.vars.get(kind.routed_cidr_var, kind.routed_cidr_default))


def _one_peer(
    components: dict[str, Component], comp: Component, kinds: set[str], label: str, required: bool
) -> tuple[str, str] | None:
    cands = [
        (other.name, shared[0])
        for other in components.values()
        if other.kind.name in kinds and (shared := _shared(comp, other))
    ]
    if len(cands) > 1 or (required and not cands):
        bound = "exactly" if required else "at most"
        raise SpecError(
            f"components.{comp.name}",
            f"needs {bound} one {label} on a shared network, found {len(cands)}",
        )
    return cands[0] if cands else None


# The peers of the apps that run one container each: role, the kinds that fill it, how an
# error names them, and whether the app needs one. Each finds its peer on a shared network.
_APP_PEERS: dict[str, tuple[tuple[str, set[str], str, bool], ...]] = {
    "grafana": (
        ("core", {"opennms-core"}, "opennms-core", False),
        ("timeseries", {"mimir", "victoriametrics"}, "metric store", False),
        ("prometheus", {"prometheus"}, "prometheus", False),
        ("profiles", {"pyroscope"}, "pyroscope", False),
    ),
    "kafbat": (("broker", {"kafka"}, "kafka", True),),
    "pgadmin": (("database", {"postgresql"}, "postgresql component", True),),
}


def _resolve_peers(components: dict[str, Component]) -> None:
    cores = [c for c in components.values() if c.kind.name == "opennms-core"]
    minions = [c for c in components.values() if c.kind.name == "opennms-minion"]
    for core in cores:
        if "opennms_datasource_db_host" not in core.vars:
            db = _one_peer(components, core, {"postgresql"}, "postgresql component", True)
            assert db is not None
            if components[db[0]].count != 1:
                raise SpecError(f"components.{db[0]}.count", "must be 1 when a core uses it")
            core.peers["database"] = db
        for role, kinds, label in (
            ("broker", {"kafka"}, "kafka"),
            ("flows", {"elasticsearch"}, "elasticsearch"),
            ("timeseries", {"mimir", "victoriametrics"}, "metric store"),
            ("profiles", {"pyroscope"}, "pyroscope"),
        ):
            peer = _one_peer(components, core, kinds, label, False)
            if peer is not None:
                core.peers[role] = peer
    for sentinel in (c for c in components.values() if c.kind.name == "opennms-sentinel"):
        _resolve_sentinel(components, sentinel, cores)
    for mon in (c for c in components.values() if c.kind.name == "monitoring"):
        for role, kind, label in (
            ("database", "postgresql", "postgresql component"),
            ("broker", "kafka", "kafka"),
        ):
            if any(c.kind.name == kind for c in components.values()):
                peer = _one_peer(components, mon, {kind}, label, True)
                assert peer is not None
                mon.peers[role] = peer
        db = mon.peers.get("database")
        for core in cores:
            core_db = core.peers.get("database")
            if db and core_db and db[1] != core_db[1]:
                raise SpecError(
                    f"components.{mon.name}",
                    f"must reach {db[0]} on {core_db[1]} like the core {core.name}, not on {db[1]}",
                )
    for app in components.values():
        for role, kinds, label, required in _APP_PEERS.get(app.kind.name, ()):
            peer = _one_peer(components, app, kinds, label, required)
            if peer is not None:
                app.peers[role] = peer
    # Cores first: a minion's broker is checked against every core's.
    for minion in minions:
        peer = _one_peer(components, minion, {"kafka"}, "kafka", True)
        assert peer is not None
        minion.peers["broker"] = peer
        for core in cores:
            if core.peers.get("broker", (None,))[0] != peer[0]:
                raise SpecError(
                    f"components.{minion.name}",
                    f"uses {peer[0]} but {core.name} does not; "
                    f"a core and its minions must share one kafka",
                )
    for broker in components.values():
        if broker.kind.name == "kafka":
            _resolve_broker_segment(components, broker)
    for store in components.values():
        if store.kind.name == "mimir":
            _resolve_store_segment(store, cores)


def _resolve_sentinel(
    components: dict[str, Component], sentinel: Component, cores: list[Component]
) -> None:
    """A Sentinel persists flows: it needs the database, the cores' kafka and an elasticsearch."""
    where = f"components.{sentinel.name}"
    if not cores:
        raise SpecError(
            where, "needs an opennms-core in the spec; the core creates the database schema"
        )
    db = None
    # As for a core: a database host in `vars` names a database outside the spec.
    if "opennms_datasource_db_host" not in sentinel.vars:
        db = _one_peer(components, sentinel, {"postgresql"}, "postgresql component", True)
        assert db is not None
        if components[db[0]].count != 1:
            raise SpecError(f"components.{db[0]}.count", "must be 1 when a sentinel uses it")
    broker = _one_peer(components, sentinel, {"kafka"}, "kafka", True)
    flows = _one_peer(components, sentinel, {"elasticsearch"}, "elasticsearch", True)
    assert broker is not None and flows is not None
    for core in cores:
        core_db = core.peers.get("database")
        if db and not core_db:
            raise SpecError(
                where,
                f"would use {db[0]} but {core.name} sets opennms_datasource_db_host; "
                f"set the same opennms_datasource_db_host in the vars of {sentinel.name}",
            )
        # PostgreSQL permits one network, the one the core reaches it on.
        if db and core_db and db[1] != core_db[1]:
            raise SpecError(
                where,
                f"must reach {db[0]} on {core_db[1]} like the core {core.name}, not on {db[1]}",
            )
        if core.peers.get("broker", (None,))[0] != broker[0]:
            raise SpecError(
                where,
                f"uses {broker[0]} but {core.name} does not; "
                f"a core and its sentinels must share one kafka",
            )
        # The core reads flows from the store the sentinel writes them to.
        if core.peers.get("flows", (None,))[0] != flows[0]:
            raise SpecError(
                where,
                f"persists flows to {flows[0]} but {core.name} does not reach it; "
                f"put {core.name} on a network it shares with {flows[0]}",
            )
    if db:
        sentinel.peers["database"] = db
    sentinel.peers.update(broker=broker, flows=flows)


def _resolve_store_segment(store: Component, cores: list[Component]) -> None:
    """Mimir advertises one address, so every core that writes to it uses the same network."""
    users = [c for c in cores if c.peers.get("timeseries", (None,))[0] == store.name]
    nets = {c.peers["timeseries"][1] for c in users}
    if len(nets) > 1:
        raise SpecError(
            f"components.{store.name}",
            f"is reached over {sorted(nets)}; a mimir advertises one address, "
            f"so all cores must share one network with it",
        )
    if users:
        store.peers["core"] = (users[0].name, users[0].peers["timeseries"][1])


def _resolve_broker_segment(components: dict[str, Component], broker: Component) -> None:
    """Pick the one network every client reaches the broker on; it is what Kafka advertises."""
    clients = [c for c in components.values() if c.peers.get("broker", (None,))[0] == broker.name]
    if not clients:
        if broker.networks:
            broker.peers["clients"] = (broker.name, broker.networks[0])
        return
    first = clients[0]
    common = _shared(first, broker)
    for client in clients[1:]:
        common = [n for n in common if n in client.networks]
        if not common:
            raise SpecError(
                f"components.{client.name}",
                f"reaches {broker.name} on no network that {first.name} also uses; "
                f"a kafka advertises one address, so all its clients share one network with it",
            )
    for client in clients:
        client.peers["broker"] = (broker.name, common[0])
    broker.peers["clients"] = (broker.name, common[0])


def _parse_outside(base: str, kind: Kind, raw: dict) -> Outside | None:
    if "outside" not in raw:
        if kind.name == "gateway":
            raise SpecError(f"{base}.outside", "is required")
        return None
    if kind.name == "monitoring":
        raise SpecError(
            f"{base}.outside",
            "moved to a gateway component in olab 0.7.0; "
            "add a component of kind gateway and put outside there",
        )
    if kind.name != "gateway":
        raise SpecError(f"{base}.outside", "is only valid on a gateway component")
    o = raw["outside"]
    where = f"{base}.outside"
    address = o["address"]
    if address == "dhcp":
        return Outside("dhcp")
    try:
        iface = ip_interface(address)
    except ValueError as e:
        raise SpecError(
            f"{where}.address", f"{e}; use dhcp or an address like 203.0.113.50/24"
        ) from None
    if not isinstance(iface, IPv4Interface) or "/" not in address:
        raise SpecError(f"{where}.address", "must be dhcp or an IPv4 address with a prefix length")
    if "gateway" not in o:
        raise SpecError(f"{where}.gateway", "is required with a fixed address")
    try:
        gateway = IPv4Address(o["gateway"])
    except ValueError as e:
        raise SpecError(f"{where}.gateway", str(e)) from None
    if gateway not in iface.network:
        raise SpecError(f"{where}.gateway", f"{gateway} is not in {iface.network}")
    if not o.get("dns"):
        raise SpecError(f"{where}.dns", "is required with a fixed address")
    dns = []
    for i, d in enumerate(o["dns"]):
        try:
            dns.append(IPv4Address(d))
        except ValueError as e:
            raise SpecError(f"{where}.dns[{i}]", str(e)) from None
    return Outside(address, gateway, dns)


def load_spec(path: Path) -> Spec:
    """Read and check the spec file at `path`. Raises SpecError for the first problem."""
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text())
    except OSError as e:
        raise SpecError("", f"cannot read {path}: {e.strerror or 'I/O error'}") from None
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(e, "problem", None) or "syntax error"
        raise SpecError("", f"not valid YAML{where}: {problem}") from None
    return parse_spec(data, path.resolve().parent)


def parse_spec(data: Any, base_dir: Path) -> Spec:
    """Check a spec given as the data of its YAML document. Raises SpecError.

    The `post_deploy` playbooks are relative to `base_dir`.
    """
    _reject_size_strings(data)
    _check_shape(data)

    components: dict[str, Component] = {}
    for name, raw in data["components"].items():
        base = f"components.{name}"
        kind = KINDS.get(raw["kind"])
        if kind is None:
            raise SpecError(
                f"{base}.kind", f"unknown kind {raw['kind']!r}, use one of {sorted(KINDS)}"
            )
        try:
            size = parse_resources(raw["resources"])
        except ResourceError as e:
            raise SpecError(f"{base}.resources.{e.field}", e.message) from None
        count = raw.get("count", 1)
        if kind.max_count is not None and count > kind.max_count:
            n = kind.max_count
            raise SpecError(
                f"{base}.count",
                f"{kind.name} supports {'one instance' if n == 1 else f'{n} instances'}",
            )
        nets = raw.get("networks", [])
        for i, net in enumerate(nets):
            if net == "mgmt":
                raise SpecError(f"{base}.networks[{i}]", "mgmt is always attached, do not list it")
        if kind.name == "gateway" and nets:
            raise SpecError(f"{base}.networks", "a gateway sits on mgmt only")
        if len(set(nets)) != len(nets):
            raise SpecError(f"{base}.networks", "lists a network twice")
        routes = [Route(r["via"], r.get("to")) for r in raw.get("routes", [])]
        for i, r in enumerate(routes):
            if r.to is not None:
                try:
                    ip_network(r.to)
                except ValueError as e:
                    raise SpecError(f"{base}.routes[{i}].to", str(e)) from None
        outside = _parse_outside(base, kind, raw)
        if "profiling" in raw and kind.name != "monitoring":
            raise SpecError(f"{base}.profiling", "is only valid on a monitoring component")
        components[name] = Component(
            name=name,
            kind=kind,
            version=raw["version"],
            size=size,
            count=count,
            networks=list(nets),
            routes=routes,
            vars=dict(raw.get("vars", {})),
            outside=outside,
            profiling=raw.get("profiling", True),
        )

    for name, comp in components.items():
        for i, r in enumerate(comp.routes):
            via = components.get(r.via)
            where = f"components.{name}.routes[{i}].via"
            if via is None:
                raise SpecError(where, f"no component named {r.via!r}")
            if r.to is None and routed_cidr(via) is None:
                raise SpecError(
                    f"components.{name}.routes[{i}]", f"{r.via} has no routed network, set `to`"
                )
            if not set(comp.networks) & set(via.networks):
                raise SpecError(where, f"{name} and {r.via} share no internal network")

    monitors = [n for n, c in components.items() if c.kind.name == "monitoring"]
    if len(monitors) > 1:
        raise SpecError(f"components.{monitors[1]}", "only one monitoring component is allowed")

    gateways = [n for n, c in components.items() if c.kind.name == "gateway"]
    if len(gateways) > 1:
        raise SpecError(f"components.{gateways[1]}", "only one gateway component is allowed")

    _resolve_peers(components)

    networks: list[str] = []
    for comp in components.values():
        for net in comp.networks:
            if net not in networks:
                networks.append(net)

    external = {
        n: External(n, e["address"], e["user"], list(e.get("groups", [])), dict(e.get("vars", {})))
        for n, e in data.get("external", {}).items()
    }
    return Spec(
        name=data["name"],
        description=data.get("description", ""),
        components=components,
        external=external,
        post_deploy=[base_dir / p for p in data.get("post_deploy", [])],
        networks=networks,
        measurement=bool(data.get("measurement", False)),
    )
