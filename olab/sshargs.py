# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""SSH options for reaching a VM through the jump host.

OpenSSH does not pass -o or -i options to a ProxyJump hop, so the hop is spelled out
as a ProxyCommand that carries the same options as the outer connection.
"""

from __future__ import annotations

import shlex
from pathlib import Path

# How long olab waits for a booted VM to answer: SSH_ATTEMPTS tries, SSH_DELAY seconds apart.
SSH_ATTEMPTS = 60
SSH_DELAY = 5.0


def _options(private_key: Path, known_hosts: Path) -> list[str]:
    return [
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "IdentitiesOnly=yes",
        # Long quiet tasks (an OpenNMS restart, a package download) dropped idle
        # connections; a probe every 30 s keeps them up and gives up after 3 minutes.
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=6",
        "-i", str(private_key),
    ]  # fmt: skip


def split_port(jump_host: str) -> tuple[str, str | None]:
    host, sep, port = jump_host.rpartition(":")
    if sep and port.isdigit():
        return host, port
    return jump_host, None


def ssh_direct_args(private_key: Path, known_hosts: Path) -> list[str]:
    """Return ssh arguments for connecting straight to a host, such as the jump host itself."""
    return _options(private_key, known_hosts)


def ssh_common_args(jump_host: str, private_key: Path, known_hosts: Path) -> list[str]:
    """Return ssh arguments for a target behind `jump_host` (`[user@]host[:port]`)."""
    host, port = split_port(jump_host)
    proxy = ["ssh", *_options(private_key, known_hosts)]
    if port:
        proxy += ["-p", port]
    proxy += ["-W", "%h:%p", host]
    return [*_options(private_key, known_hosts), "-o", f"ProxyCommand={shlex.join(proxy)}"]
