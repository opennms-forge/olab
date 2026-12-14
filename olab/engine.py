# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Check the container engine a Compose lab runs on, through the Docker CLI and Engine API."""

from __future__ import annotations

import json
import re
from ipaddress import IPv4Network, ip_network
from typing import TYPE_CHECKING

from olab.run import RunError

if TYPE_CHECKING:
    from olab.checks import CheckResult
    from olab.run import Runner

MIN_COMPOSE = (2, 23, 1)
_MIN_COMPOSE_TEXT = "2.23.1"
# The route helpers' healthcheck sets start_interval, which the engine accepts from API 1.44.
MIN_ENGINE_API = (1, 44)
_MIN_ENGINE_API_TEXT = "1.44"


def _version(text: str) -> tuple[int, ...]:
    """The numbers of a version such as 1.44, v5.5.0 or 2.20.3; () when there are none."""
    found = re.match(r"v?(\d+(?:\.\d+)*)", text)
    return tuple(map(int, found[1].split("."))) if found else ()


def engine_gate(
    runner: Runner, env: dict[str, str] | None, lab_memory_mib: int
) -> list[CheckResult]:
    """Check that the engine answers, Compose is recent enough and the engine has the lab's memory.

    Returns one result per check and stops at the first fail. `lab_memory_mib` is what
    the lab's containers add up to; 0 skips the memory check, as a plain `olab check` has no lab.
    """
    # Imported here because olab.checks imports this module.
    from olab.checks import CheckResult, key

    def ask(*argv: str) -> str:
        return runner.run(["docker", *argv], env=env, quiet=True, capture=True) or ""

    engine, compose, memory = (key("compose", s) for s in ("engine", "compose", "memory"))
    try:
        # `docker version` exits non-zero when it reaches no server.
        api = ask("version", "--format", "{{.Server.APIVersion}}").strip()
    except RunError:
        return [
            CheckResult(
                engine,
                "fail",
                "the container engine does not answer; start it, "
                "for example the Docker Desktop app or `systemctl start docker`",
            )
        ]
    if _version(api) < MIN_ENGINE_API:
        return [
            CheckResult(
                engine,
                "fail",
                f"Docker Engine API {_MIN_ENGINE_API_TEXT} (Docker 25) or newer is needed, "
                f"found {api or 'no answer'}",
            )
        ]
    results = [CheckResult(engine, "pass", f"the engine answers with Docker Engine API {api}")]

    try:
        version = ask("compose", "version", "--short").strip()
    except RunError:
        version = ""
    # Compose answers 2.20.3, v5.5.0 or 5.5.0.
    if _version(version) < MIN_COMPOSE:
        shown = version or "no answer"
        return [
            *results,
            CheckResult(
                compose,
                "fail",
                f"Docker Compose {_MIN_COMPOSE_TEXT} or newer is needed, found {shown}",
            ),
        ]
    results.append(CheckResult(compose, "pass", f"Docker Compose {version}"))

    if lab_memory_mib:
        try:
            have_mib = int(ask("info", "--format", "{{.MemTotal}}").strip()) // (1024 * 1024)
        except (RunError, ValueError):
            results.append(
                CheckResult(
                    memory,
                    "fail",
                    f"the lab needs {lab_memory_mib} MiB and `docker info` "
                    "does not report the engine's memory",
                )
            )
            return results
        if have_mib < lab_memory_mib:
            results.append(
                CheckResult(
                    memory,
                    "fail",
                    f"the lab needs {lab_memory_mib} MiB and the engine has {have_mib} MiB; "
                    "raise the engine's memory limit, for example in Docker Desktop",
                )
            )
        else:
            results.append(CheckResult(memory, "pass", f"the engine has {have_mib} MiB"))
    return results


def engine_subnets(runner: Runner, env: dict[str, str] | None) -> set[IPv4Network]:
    """The IPv4 subnets of every network on the engine, which a new lab must not overlap.

    Raises RunError when the engine does not answer.
    """

    def ask(*argv: str) -> str:
        return runner.run(["docker", *argv], env=env, quiet=True, capture=True) or ""

    names = ask("network", "ls", "--format", "{{.ID}}").split()
    if not names:
        return set()
    out = set()
    for net in json.loads(ask("network", "inspect", *names)):
        # host and none have no IPAM config, and a dual-stack network lists its IPv6 subnet.
        for config in (net.get("IPAM") or {}).get("Config") or []:
            subnet = ip_network(config["Subnet"]) if config.get("Subnet") else None
            if isinstance(subnet, IPv4Network):
                out.add(subnet)
    return out
