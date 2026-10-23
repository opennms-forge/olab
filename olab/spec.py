# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Load and validate a deployment spec."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

# olab requires Python >= 3.12, so the Python 3.7 compatibility rule does not apply.
# nosemgrep: python.lang.compatibility.python37.python37-compatibility-importlib2
from importlib import resources
from ipaddress import ip_network
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from olab.kinds import KINDS, Kind
from olab.sizes import SIZES


class SpecError(Exception):
    """A spec problem. `path` is the location in the spec, e.g. components.core.size."""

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


@dataclass
class Component:
    name: str
    kind: Kind
    version: str
    size: str
    count: int = 1
    disk_gb: int | None = None
    networks: list[str] = field(default_factory=list)
    routes: list[Route] = field(default_factory=list)
    vars: dict[str, Any] = field(default_factory=dict)


@dataclass
class Spec:
    name: str
    description: str
    components: dict[str, Component]
    external: dict[str, External]
    post_deploy: list[Path]
    networks: list[str]


def _fmt_path(parts) -> str:
    out = ""
    for p in parts:
        if isinstance(p, int):
            out += f"[{p}]"
        else:
            out += f".{p}" if out else str(p)
    return out


def _schema() -> dict:
    text = resources.files("olab").joinpath("schema", "spec-v1.json").read_text()
    return json.loads(text)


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
            raise SpecError(_fmt_path(parts), "is not a known key")
    if err.validator == "propertyNames":
        raise SpecError(_fmt_path(parts), err.message)
    raise SpecError(_fmt_path(parts), err.message)


def load_spec(path: Path) -> Spec:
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
    _check_shape(data)

    components: dict[str, Component] = {}
    for name, raw in data["components"].items():
        base = f"components.{name}"
        kind = KINDS.get(raw["kind"])
        if kind is None:
            raise SpecError(
                f"{base}.kind", f"unknown kind {raw['kind']!r}, use one of {sorted(KINDS)}"
            )
        if raw["size"] not in SIZES:
            raise SpecError(
                f"{base}.size", f"unknown size {raw['size']!r}, use one of {list(SIZES)}"
            )
        nets = raw.get("networks", [])
        for i, net in enumerate(nets):
            if net == "mgmt":
                raise SpecError(f"{base}.networks[{i}]", "mgmt is always attached, do not list it")
        if len(set(nets)) != len(nets):
            raise SpecError(f"{base}.networks", "lists a network twice")
        routes = [Route(r["via"], r.get("to")) for r in raw.get("routes", [])]
        for i, r in enumerate(routes):
            if r.to is not None:
                try:
                    ip_network(r.to)
                except ValueError as e:
                    raise SpecError(f"{base}.routes[{i}].to", str(e)) from None
        components[name] = Component(
            name=name,
            kind=kind,
            version=raw["version"],
            size=raw["size"],
            count=raw.get("count", 1),
            disk_gb=raw.get("disk_gb"),
            networks=list(nets),
            routes=routes,
            vars=dict(raw.get("vars", {})),
        )

    for name, comp in components.items():
        for i, r in enumerate(comp.routes):
            via = components.get(r.via)
            where = f"components.{name}.routes[{i}].via"
            if via is None:
                raise SpecError(where, f"no component named {r.via!r}")
            if not set(comp.networks) & set(via.networks):
                raise SpecError(where, f"{name} and {r.via} share no internal network")

    networks: list[str] = []
    for comp in components.values():
        for net in comp.networks:
            if net not in networks:
                networks.append(net)

    external = {
        n: External(n, e["address"], e["user"], list(e.get("groups", [])), dict(e.get("vars", {})))
        for n, e in data.get("external", {}).items()
    }
    base_dir = path.resolve().parent
    return Spec(
        name=data["name"],
        description=data.get("description", ""),
        components=components,
        external=external,
        post_deploy=[base_dir / p for p in data.get("post_deploy", [])],
        networks=networks,
    )
