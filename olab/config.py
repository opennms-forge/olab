# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Load and validate the per-user provider config."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

# olab requires Python >= 3.13, so the Python 3.7 compatibility rule does not apply.
# nosemgrep: python.lang.compatibility.python37.python37-compatibility-importlib2
from importlib import resources
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from olab.spec import _fmt_path

DEFAULT_CONFIG = Path("~/.config/olab/config.yml")
DEFAULT_INTERNAL_CIDR = IPv4Network("198.18.0.0/16")


class ConfigError(Exception):
    """A config problem. `path` is the location in the config, when one applies."""

    def __init__(self, message: str, path: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.path = path

    def __str__(self) -> str:
        return f"{self.path}: {self.message}" if self.path else self.message


@dataclass(frozen=True)
class MgmtNet:
    cidr: IPv4Network
    gateway: IPv4Address
    dns: list[IPv4Address]
    range_start: IPv4Address
    range_end: IPv4Address
    bridge: str | None = None
    vlan: int | None = None
    network: str | None = None
    portgroup: str | None = None


@dataclass(frozen=True)
class OutsideNet:
    bridge: str | None = None
    vlan: int | None = None
    network: str | None = None
    portgroup: str | None = None


@dataclass(frozen=True)
class NumaNode:
    cpus: str
    cpu_count: int
    memory_mib: int


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    # None only on vmware: a vCenter without one runs gateway labs only.
    jump_host: str | None
    # None only on compose: containers have no management network.
    mgmt: MgmtNet | None
    internal_cidr: IPv4Network = DEFAULT_INTERNAL_CIDR
    outside: OutsideNet | None = None
    # proxmox
    endpoint: str | None = None
    api_token_env: str | None = None
    insecure: bool = False
    node: str | None = None
    storage: str | None = None
    snippets_datastore: str | None = None
    template_vm_id: int | None = None
    vm_id_range: tuple[int, int] | None = None
    internal_bridge: str | None = None
    vlan_range: tuple[int, int] | None = None
    # proxmox and kvm
    numa: tuple[NumaNode, ...] | None = None
    # kvm
    uri: str | None = None
    storage_pool: str | None = None
    # vmware
    server: str | None = None
    user: str | None = None
    password_env: str | None = None
    datacenter: str | None = None
    cluster: str | None = None
    datastore: str | None = None
    folder: str | None = None
    host: str | None = None
    template: str | None = None
    switch: str | None = None

    @property
    def secret_env(self) -> str | None:
        """Name of the environment variable that holds the provider credential, if any."""
        return self.api_token_env or self.password_env

    def secret(self) -> str:
        """Read the credential from the environment now. It is never stored on the object."""
        key = "api_token_env" if self.api_token_env else "password_env"
        if not self.secret_env:
            raise ConfigError(f"provider {self.name} has no {key}", f"providers.{self.name}")
        value = os.environ.get(self.secret_env)
        if not value:
            what = "API token" if self.api_token_env else "password"
            raise ConfigError(
                f"environment variable {self.secret_env} is not set, "
                f"export it with the {self.name} {what}",
                f"providers.{self.name}.{key}",
            )
        return value


@dataclass(frozen=True)
class Config:
    # None only when every configured provider is compose.
    ssh_public_key: Path | None
    ssh_private_key: Path | None
    providers: dict[str, ProviderConfig]
    default_provider: str | None = None

    def provider(self, name: str) -> ProviderConfig:
        try:
            return self.providers[name]
        except KeyError:
            raise ConfigError(
                f"unknown provider {name!r}, configured: {sorted(self.providers)}",
                f"providers.{name}",
            ) from None

    def base_env(self) -> dict[str, str]:
        """The process environment without any provider's secret variable."""
        names = {p.secret_env for p in self.providers.values() if p.secret_env}
        return {k: v for k, v in os.environ.items() if k not in names}


def _schema() -> dict:
    text = resources.files("olab").joinpath("schema", "config-v1.json").read_text()
    return json.loads(text)


def _generic_message(err) -> str:
    """Describe a schema failure without echoing the offending value."""
    v, want = err.validator, err.validator_value
    if v == "type":
        names = [want] if isinstance(want, str) else list(want)
        return "must be of type " + " or ".join(names)
    if v == "pattern":
        return f"must match {want}"
    if v == "enum":
        return f"must be one of {list(want)}"
    if v == "const":
        return f"must be {want!r}"
    if v in ("minimum", "maximum", "minLength", "minProperties"):
        return f"violates {v} {want}"
    return f"is invalid ({v})"


def _check_shape(data: Any) -> None:
    if not isinstance(data, dict):
        raise ConfigError("the config must be a mapping at the top level")
    errors = sorted(
        Draft202012Validator(_schema()).iter_errors(data),
        key=lambda e: [str(p) for p in e.absolute_path],
    )
    if not errors:
        return
    err = errors[0]
    parts = list(err.absolute_path)
    if err.validator == "required":
        parts.append([k for k in err.validator_value if k not in err.instance][0])
        raise ConfigError("is required", _fmt_path(parts))
    if err.validator == "additionalProperties":
        extra = sorted(set(err.instance) - set(err.schema.get("properties", {})))
        if extra:
            parts.append(extra[0])
            raise ConfigError("is not a known key", _fmt_path(parts))
    raise ConfigError(_generic_message(err), _fmt_path(parts))


def _int_range(value: str, path: str) -> tuple[int, int]:
    lo, hi = (int(x) for x in value.split("-"))
    if lo > hi:
        raise ConfigError(f"start {lo} is greater than end {hi}", path)
    return lo, hi


_CPUSET = re.compile(r"[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*")


def parse_cpuset(value: str, path: str) -> list[int]:
    if not _CPUSET.fullmatch(value):
        raise ConfigError(f"{value!r} is not a cpu list, use for example 0-3,8", path)
    ids: set[int] = set()
    for part in value.split(","):
        if "-" in part:
            lo, hi = _int_range(part, path)
            ids.update(range(lo, hi + 1))
        else:
            ids.add(int(part))
    return sorted(ids)


def _numa(raw: list, base: str) -> tuple[NumaNode, ...]:
    seen: set[int] = set()
    nodes = []
    for i, item in enumerate(raw):
        path = f"{base}[{i}].cpus"
        ids = parse_cpuset(item["cpus"], path)
        dup = sorted(seen & set(ids))
        if dup:
            raise ConfigError(f"cpu {dup[0]} is already in an earlier numa node", path)
        seen.update(ids)
        nodes.append(NumaNode(item["cpus"], len(ids), item["memory_gib"] * 1024))
    return tuple(nodes)


def _addr(value: str, path: str) -> IPv4Address:
    try:
        return IPv4Address(value)
    except ValueError as e:
        raise ConfigError(str(e), path) from None


def _nic_keys(raw: dict, provider: str, base: str) -> tuple:
    """Check the per-provider NIC placement keys. Returns (bridge, network, vlan, portgroup)."""
    bridge, network, vlan = raw.get("bridge"), raw.get("network"), raw.get("vlan")
    portgroup = raw.get("portgroup")
    if provider != "vmware" and portgroup is not None:
        raise ConfigError("portgroup is a vmware key", base)
    if provider == "proxmox":
        if network is not None:
            raise ConfigError("network is a kvm key, use bridge", base)
        if bridge is None:
            raise ConfigError("bridge is required", base)
    elif provider == "vmware":
        for key, value in (("bridge", bridge), ("network", network), ("vlan", vlan)):
            if value is not None:
                raise ConfigError(f"{key} is not a vmware key, use portgroup", base)
        if portgroup is None:
            raise ConfigError("portgroup is required", base)
    else:
        if (bridge is None) == (network is None):
            raise ConfigError("set exactly one of bridge or network", base)
        if vlan is not None:
            raise ConfigError("vlan is not supported on kvm", base)
    return bridge, network, vlan, portgroup


def _mgmt(raw: dict, provider: str) -> MgmtNet:
    base = f"providers.{provider}.mgmt"
    try:
        cidr = IPv4Network(raw["cidr"])
    except ValueError as e:
        raise ConfigError(str(e), f"{base}.cidr") from None
    gateway = _addr(raw["gateway"], f"{base}.gateway")
    dns = [_addr(d, f"{base}.dns[{i}]") for i, d in enumerate(raw["dns"])]
    first, last = raw["range"].split("-")
    start = _addr(first, f"{base}.range")
    end = _addr(last, f"{base}.range")
    if gateway not in cidr:
        raise ConfigError(f"gateway {gateway} is outside {cidr}", f"{base}.gateway")
    if start not in cidr or end not in cidr:
        raise ConfigError(f"range {raw['range']} is outside {cidr}", f"{base}.range")
    if start > end:
        raise ConfigError(f"range start {start} is greater than end {end}", f"{base}.range")

    bridge, network, vlan, portgroup = _nic_keys(raw, provider, base)
    return MgmtNet(
        cidr,
        gateway,
        dns,
        start,
        end,
        bridge=bridge,
        vlan=vlan,
        network=network,
        portgroup=portgroup,
    )


def _outside(raw: dict, provider: str) -> OutsideNet:
    bridge, network, vlan, portgroup = _nic_keys(raw, provider, f"providers.{provider}.outside")
    return OutsideNet(bridge=bridge, vlan=vlan, network=network, portgroup=portgroup)


def _internal_cidr(raw: dict, base: str) -> IPv4Network:
    value = raw.get("internal", {}).get("cidr")
    if value is None:
        return DEFAULT_INTERNAL_CIDR
    path = f"{base}.internal.cidr"
    if "/" not in value:
        raise ConfigError(f"{value} needs a prefix length, for example {value}/16", path)
    try:
        cidr = IPv4Network(value)
    except ValueError as e:
        raise ConfigError(str(e), path) from None
    if cidr.prefixlen > 24:
        raise ConfigError(f"{cidr} must be a /24 or shorter", path)
    return cidr


def _provider(name: str, raw: dict) -> ProviderConfig:
    base = f"providers.{name}"
    if name == "compose":
        return ProviderConfig(
            name=name, jump_host=None, mgmt=None, internal_cidr=_internal_cidr(raw, base)
        )
    jump_host = raw.get("jump_host")
    if jump_host is not None and str(jump_host).startswith("-"):
        # ssh would read it as an option.
        raise ConfigError(f"{jump_host} is not a host name", f"{base}.jump_host")
    mgmt = _mgmt(raw["mgmt"], name)
    internal_cidr = _internal_cidr(raw, base)
    outside = _outside(raw["outside"], name) if "outside" in raw else None
    if name == "proxmox":
        return ProviderConfig(
            name=name,
            jump_host=jump_host,
            mgmt=mgmt,
            internal_cidr=internal_cidr,
            outside=outside,
            endpoint=raw["endpoint"],
            api_token_env=raw["api_token_env"],
            insecure=raw.get("insecure", False),
            node=raw["node"],
            storage=raw["storage"],
            snippets_datastore=raw["snippets_datastore"],
            template_vm_id=raw.get("template_vm_id"),
            vm_id_range=_int_range(raw["vm_id_range"], f"{base}.vm_id_range"),
            internal_bridge=raw["internal"]["bridge"],
            vlan_range=_int_range(raw["internal"]["vlan_range"], f"{base}.internal.vlan_range"),
            numa=_numa(raw["numa"], f"{base}.numa") if "numa" in raw else None,
        )
    if name == "vmware":
        return ProviderConfig(
            name=name,
            jump_host=jump_host,
            mgmt=mgmt,
            internal_cidr=internal_cidr,
            outside=outside,
            server=raw["server"],
            user=raw["user"],
            password_env=raw["password_env"],
            insecure=raw.get("insecure", False),
            datacenter=raw["datacenter"],
            cluster=raw["cluster"],
            datastore=raw["datastore"],
            folder=raw["folder"],
            host=raw.get("host"),
            template=raw.get("template"),
            switch=raw["internal"]["switch"],
            vlan_range=_int_range(raw["internal"]["vlan_range"], f"{base}.internal.vlan_range"),
        )
    return ProviderConfig(
        name=name,
        jump_host=jump_host,
        mgmt=mgmt,
        internal_cidr=internal_cidr,
        outside=outside,
        uri=raw["uri"],
        storage_pool=raw["storage_pool"],
        numa=_numa(raw["numa"], f"{base}.numa") if "numa" in raw else None,
    )


def _key_path(value: str) -> Path:
    """Expand ~/ against OLAB_HOST_HOME when set: in the container HOME is container-local (#44)."""
    host_home = os.environ.get("OLAB_HOST_HOME")
    if host_home and (value == "~" or value.startswith("~/")):
        return Path(host_home) / value[2:]
    return Path(value).expanduser()


def load_config(path: Path | None = None) -> Config:
    if path is None:
        path = Path(os.environ.get("OLAB_CONFIG") or DEFAULT_CONFIG)
    path = Path(path).expanduser()
    try:
        data = yaml.safe_load(path.read_text())
    except FileNotFoundError:
        raise ConfigError(f"config file {path} not found, run `olab web` to write one") from None
    except OSError as e:
        raise ConfigError(f"cannot read config file {path}: {e.strerror or 'I/O error'}") from None
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(e, "problem", None) or "syntax error"
        raise ConfigError(f"{path} is not valid YAML{where}: {problem}") from None
    _check_shape(data)
    providers = {n: _provider(n, raw) for n, raw in data["providers"].items()}
    default = data.get("default_provider")
    if default is not None and default not in providers:
        raise ConfigError(f"{default!r} is not under providers", "default_provider")
    keys = {}
    for key in ("ssh_public_key", "ssh_private_key"):
        if key in data:
            keys[key] = _key_path(data[key])
        elif providers.keys() != {"compose"}:
            raise ConfigError("required when a VM provider is configured", key)
        else:
            keys[key] = None
    return Config(
        **keys,
        providers=providers,
        default_provider=default,
    )
