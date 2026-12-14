# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Check the container engine a Compose lab runs on, through the Docker CLI and Engine API."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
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
    runner: Runner, env: dict[str, str] | None, lab_memory_mib: int, cpu_probe_image: str = ""
) -> list[CheckResult]:
    """Check that the engine answers, Compose is recent enough, the engine has the lab's memory
    and its CPU runs the lab's OpenNMS image.

    Returns one result per check and stops at the first fail. `lab_memory_mib` is what
    the lab's containers add up to; 0 skips the memory check, as a plain `olab check` has no lab.
    `cpu_probe_image` is the lab's OpenNMS image; "" skips the CPU check. On an x86_64
    engine the check starts it once, which pulls it when the engine does not have it.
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
        results.append(_memory(ask, memory, lab_memory_mib))
    if cpu_probe_image and not any(r.status == "fail" for r in results):
        try:
            arch = ask("info", "--format", "{{.Architecture}}").strip()
        except RunError:
            arch = ""
        # The arm64 images have no CPU floor, and an engine that names no architecture
        # fails `olab up` loudly enough on its own.
        if arch == "x86_64":
            results.append(_cpu(runner, env, key("compose", "cpu"), cpu_probe_image))
    return results


def _memory(ask: Callable[..., str], memory: str, lab_memory_mib: int) -> CheckResult:
    """Whether the engine has `lab_memory_mib` MiB, as `docker info` reports it."""
    from olab.checks import CheckResult

    try:
        have_mib = int(ask("info", "--format", "{{.MemTotal}}").strip()) // (1024 * 1024)
    except (RunError, ValueError):
        return CheckResult(
            memory,
            "fail",
            f"the lab needs {lab_memory_mib} MiB and `docker info` "
            "does not report the engine's memory",
        )
    if have_mib < lab_memory_mib:
        return CheckResult(
            memory,
            "fail",
            f"the lab needs {lab_memory_mib} MiB and the engine has {have_mib} MiB; "
            "raise the engine's memory limit, for example in Docker Desktop",
        )
    return CheckResult(memory, "pass", f"the engine has {have_mib} MiB")


def _cpu(runner: Runner, env: dict[str, str] | None, cpu: str, image: str) -> CheckResult:
    """Whether the engine's CPU runs `image`, by starting it with /bin/true as entrypoint.

    The dynamic loader checks the CPU level before any program runs, so this fails on
    exactly the engines where the image's own services would. Prints one line to stderr
    first, as the run pulls the image when the engine does not have it.
    """
    from olab.checks import CheckResult

    print(f"checking the engine's CPU with {image}; the first run pulls it", file=sys.stderr)
    try:
        # Captured, as the loader's message goes to stderr and /bin/true prints nothing.
        runner.run(
            ["docker", "run", "--rm", "--entrypoint", "/bin/true", image],
            env=env,
            quiet=True,
            capture=True,
        )
    except RunError as e:
        if "x86-64-v3" in e.output:
            return CheckResult(
                cpu,
                "fail",
                f"the engine's CPU lacks AVX2 (x86-64-v3), which {image} needs; "
                "give the VM a host CPU type (for example host on Proxmox) "
                "or use a native amd64 or arm64 engine",
            )
        # The Docker CLI ends a daemon error with a hint to its help; the error is the
        # line it prefixes with "docker:".
        lines = [line for line in e.output.splitlines() if line.strip()]
        reason = next(
            (line for line in reversed(lines) if line.startswith("docker:")),
            lines[-1] if lines else str(e),
        )
        return CheckResult(cpu, "fail", f"cannot start {image}: {reason}")
    return CheckResult(cpu, "pass", f"the engine's CPU runs {image}")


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
