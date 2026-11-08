# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Read a libvirt host over ssh to its jump host, and parse what virsh and ip print.

Every parser returns an empty result on text it cannot read; none raises.
"""

from __future__ import annotations

import json
import shlex
import xml.etree.ElementTree as ET
from ipaddress import IPv4Interface
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from olab.config import ConfigError
from olab.sshargs import split_port, ssh_direct_args

if TYPE_CHECKING:
    from olab.config import Config, ProviderConfig
    from olab.run import Runner

SYSTEM = "qemu:///system"
SESSION = "qemu:///session"
VIRSH = ("virsh", "--connect", SYSTEM)


def jump_argv(key: Path, jump_host: str, known_hosts: Path) -> list[str]:
    """Return the ssh argv up to and including the jump host, ready for a remote command."""
    host, port = split_port(jump_host)
    argv = ["ssh", *ssh_direct_args(key, known_hosts)]
    if port:
        argv += ["-p", port]
    return [*argv, host]


def remote(
    runner: Runner,
    key: Path,
    jump_host: str,
    known_hosts: Path,
    env: dict[str, str] | None,
    command: str,
) -> str:
    """Run `command` on the jump host and return its stdout; a failure raises RunError."""
    argv = [*jump_argv(key, jump_host, known_hosts), command]
    return runner.run(argv, env=env, quiet=True, capture=True) or ""


def command(*parts: str) -> str:
    """Return a remote command line with each part quoted for the login shell.

    ssh hands the command to the remote shell, so a config value such as a pool name
    must stay one argument and never run as a second command.
    """
    return shlex.join(parts)


def connect_uri(uri: str | None) -> str:
    """Return the local URI virsh on the host connects to for the provider's `uri`.

    virsh runs on the jump host, so a qemu+ssh:// uri becomes its local form:
    the session daemon when the uri path ends with /session, else the system one.
    """
    path = urlsplit(uri or "").path.rstrip("/")
    return SESSION if path.endswith("/session") else SYSTEM


def virsh(*args: str, uri: str | None = None) -> str:
    """Return a virsh command line against the libvirt daemon `uri` names, system by default."""
    return command("virsh", "--connect", connect_uri(uri), *args)


def pool(xml: str) -> tuple[str | None, str]:
    """Return the type and target path of `virsh pool-dumpxml` output, or ("", "")."""
    try:
        found = ET.fromstring(xml)
    except ET.ParseError:
        return "", ""
    return found.get("type"), (found.findtext("target/path") or "").strip()


def pool_problem(name: str | None, kind: str | None, path: str) -> str | None:
    """Return why the provider cannot use the pool for its volumes, or None."""
    if kind in ("dir", "fs", "netfs") and path.startswith("/"):
        return None
    return (
        f"pool {name} is type {kind!r} with path {path or 'none'}, "
        "a dir, fs or netfs pool with a target path is required"
    )


def pool_info(text: str) -> dict[str, str]:
    """Return the `Key: value` lines of `virsh pool-info`."""
    info = {}
    for line in text.splitlines():
        name, sep, value = line.partition(":")
        if sep and name.strip():
            info[name.strip()] = value.strip()
    return info


def _json_list(text: str) -> list[dict]:
    try:
        found = json.loads(text)
    except ValueError:
        return []
    if not isinstance(found, list):
        return []
    return [item for item in found if isinstance(item, dict)]


def bridges(json_text: str) -> list[str]:
    """Return the bridge names of `ip -j link show type bridge`."""
    return [str(i["ifname"]) for i in _json_list(json_text) if i.get("ifname")]


def bridge_address(json_text: str) -> tuple[str, str] | None:
    """Return (network, address) of the first IPv4 address in `ip -j addr show <bridge>`."""
    for link in _json_list(json_text):
        addresses = link.get("addr_info")
        for a in addresses if isinstance(addresses, list) else []:
            if not isinstance(a, dict) or a.get("family") != "inet":
                continue
            try:
                iface = IPv4Interface(f"{a['local']}/{a['prefixlen']}")
            except (KeyError, ValueError):
                return None
            return str(iface.network), str(iface.ip)
    return None


def default_gateway(json_text: str) -> str | None:
    """Return the gateway of the first route in `ip -j route show default dev <bridge>`."""
    for route in _json_list(json_text):
        if route.get("gateway"):
            return str(route["gateway"])
    return None


def network_address(xml: str) -> tuple[str, str] | None:
    """Return (network, gateway) of the first IPv4 <ip> in `virsh net-dumpxml`."""
    try:
        ip = ET.fromstring(xml).find("ip")
    except ET.ParseError:
        return None
    if ip is None:
        return None
    mask = ip.get("prefix") or ip.get("netmask")
    if mask is None:
        return None
    try:
        iface = IPv4Interface(f"{ip.get('address')}/{mask}")
    except ValueError:
        return None
    return str(iface.network), str(iface.ip)


def names(text: str) -> list[str]:
    """Return the names of a virsh `--name` listing, one per line."""
    return [line.strip() for line in text.splitlines() if line.strip()]


def volume_names(text: str) -> list[str]:
    """Return the first column of `virsh vol-list`, the rows below its rule line."""
    lines = text.splitlines()
    rule = next((i for i, line in enumerate(lines) if line.strip().startswith("---")), None)
    if rule is None:
        return []
    return [line.split()[0] for line in lines[rule + 1 :] if line.strip()]


def kvm_pool_path(
    runner: Runner,
    pcfg: ProviderConfig,
    cfg: Config,
    known_hosts: Path,
    env: dict[str, str] | None,
) -> str:
    """Ask the hypervisor for the directory of the storage pool.

    The libvirt provider reports a volume's backing path as absolute, so the root needs it.
    """
    argv = jump_argv(cfg.ssh_private_key, pcfg.jump_host, known_hosts)
    argv += ["virsh", "--connect", connect_uri(pcfg.uri), "pool-dumpxml"]
    argv.append(shlex.quote(pcfg.storage_pool or ""))
    where = "providers.kvm.storage_pool"
    kind, path = pool(runner.run(argv, env=env, quiet=True, capture=True) or "")
    if kind == "":
        raise ConfigError(f"virsh pool-dumpxml {pcfg.storage_pool} returned no pool XML", where)
    if problem := pool_problem(pcfg.storage_pool, kind, path):
        raise ConfigError(problem, where)
    return path
