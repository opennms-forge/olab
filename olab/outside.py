# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Learn the address of the gateway's outside NIC."""

from __future__ import annotations

import json
import re
import time
from ipaddress import AddressValueError, IPv4Address, IPv4Network
from pathlib import Path

from olab.allocate import Allocation
from olab.config import Config, ProviderConfig
from olab.nics import nic_name
from olab.run import RunError, Runner
from olab.spec import Spec, gateway_component
from olab.sshargs import split_port, ssh_direct_args
from olab.tofu import _mac

_sleep = time.sleep

_ADDR = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){3})/\d+$")


def domifaddr_addresses(table: str, name: str, mac: str) -> list[str]:
    """IPv4 addresses `virsh domifaddr` lists for the NIC named `name` or with MAC `mac`.

    A row whose name is "-" continues the interface above it.
    """
    found: list[str] = []
    current = False
    for line in table.splitlines():
        cols = line.split()
        if len(cols) != 4 or cols[2] not in ("ipv4", "ipv6"):
            continue
        if cols[0] != "-":
            current = cols[0] == name or cols[1].lower() == mac
        m = _ADDR.match(cols[3])
        if current and m:
            found.append(m.group(1))
    return found


class OutsideAddressError(Exception):
    """The gateway never reported an outside address."""


def pick_outside_address(candidates: list[str], exclude: list[IPv4Network]) -> IPv4Address | None:
    """Return the first IPv4 that is not loopback, link-local or in any `exclude` network."""
    for raw in candidates:
        try:
            ip = IPv4Address(raw)
        except AddressValueError:
            continue
        if ip.is_loopback or ip.is_link_local or any(ip in net for net in exclude):
            continue
        return ip
    return None


def _provider_addresses(out: str, provider: str, node_key: str, nic: str) -> list[str]:
    """The outside NIC's addresses from the tofu output of a Proxmox or vSphere root.

    Proxmox reports addresses per interface name. vSphere reports the address on the NIC
    with the default route, which is the outside NIC.
    """
    try:
        value = json.loads(out or "{}").get(node_key)
    except (ValueError, AttributeError):
        return []
    if provider == "proxmox":
        return list(value.get(nic) or []) if isinstance(value, dict) else []
    return [value] if isinstance(value, str) and value else []


def outside_address(
    runner: Runner,
    cfg: Config,
    pcfg: ProviderConfig,
    spec: Spec,
    alloc: Allocation,
    tofu_dir: Path,
    env: dict[str, str],
) -> IPv4Address | None:
    """Return the outside address of the gateway, or None without one."""
    from olab.cli import SSH_ATTEMPTS, SSH_DELAY, _known_hosts

    comp = gateway_component(spec)
    if comp is None or comp.outside is None:
        return None
    if not comp.outside.dhcp:
        return comp.outside.interface.ip
    node = next(n for n in alloc.nodes if n.component == comp.name)
    # A gateway has no internal networks, so its outside NIC comes right after mgmt.
    index = 1
    nic = nic_name(pcfg.name, index)
    # The lab's mgmt is isolated and in alloc.networks. The outside network may be the
    # provider's mgmt network, so its cidr is not excluded.
    exclude = [pcfg.internal_cidr, *(n.cidr for n in alloc.networks.values())]
    chdir = f"-chdir={tofu_dir}"
    output = "guest_addresses" if pcfg.name == "proxmox" else "default_address"
    found: list[str] = []
    last_error = ""
    for attempt in range(1, SSH_ATTEMPTS + 1):
        print(f"waiting for the outside address of {node.hostname} ({attempt}/{SSH_ATTEMPTS})")
        found = []
        try:
            if pcfg.name == "kvm":
                host, port = split_port(pcfg.jump_host)
                argv = ["ssh", *ssh_direct_args(cfg.ssh_private_key, _known_hosts())]
                if port:
                    argv += ["-p", port]
                argv += [host, "virsh", "domifaddr", node.hostname, "--source", "agent"]
                out = runner.run(argv, env=env, quiet=True, capture=True) or ""
                mac = _mac(alloc.deployment, node.key, index, pcfg.name)
                found = domifaddr_addresses(out, nic, mac)
            else:
                if attempt > 1:
                    runner.run(
                        ["tofu", chdir, "apply", "-refresh-only", "-auto-approve", "-input=false"],
                        env=env,
                        quiet=True,
                    )
                out = runner.run(
                    ["tofu", chdir, "output", "-json", output],
                    env=env,
                    quiet=True,
                    capture=True,
                )
                found = _provider_addresses(out or "", pcfg.name, node.key, nic)
        except RunError as e:
            # Not up yet, or a transient failure: try again.
            last_error = e.output.splitlines()[-1] if e.output else str(e)
        ip = pick_outside_address(found, exclude)
        if ip is not None:
            return ip
        if attempt < SSH_ATTEMPTS:
            _sleep(SSH_DELAY)
    seen = ", ".join(found) or "none"
    raise OutsideAddressError(
        f"{node.hostname} got no outside address on {nic} after {SSH_ATTEMPTS} attempts "
        f"(last seen: {seen}; last error: {last_error or 'none'})"
    )
