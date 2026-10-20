# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Run external commands (tofu, ssh, ansible-playbook)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Protocol


class RunError(Exception):
    """A command failed. The message names the program and exit code, never the environment.

    `output` holds the captured stderr of a quiet run, for the caller to show if it wants.
    """

    def __init__(
        self, argv: list[str], returncode: int, reason: str = "", output: str = ""
    ) -> None:
        super().__init__(argv[0], returncode)
        self.argv = list(argv)
        self.returncode = returncode
        self.reason = reason
        self.output = output

    def __str__(self) -> str:
        if self.reason:
            return f"{self.argv[0]}: {self.reason}"
        return f"{self.argv[0]} exited with code {self.returncode}"


class Runner(Protocol):
    def run(
        self,
        argv: list[str],
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        *,
        quiet: bool = False,
        capture: bool = False,
    ) -> str | None:
        """Run argv. `env` is the complete environment; None inherits the caller's.

        `quiet` captures the output instead of streaming it.
        `capture` also returns stdout, and implies quiet. Raises RunError on failure.
        """


class SubprocessRunner:
    """Run commands with stdout and stderr streamed to the terminal unless quiet."""

    def run(
        self,
        argv: list[str],
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        *,
        quiet: bool = False,
        capture: bool = False,
    ) -> str | None:
        try:
            proc = subprocess.run(
                argv, env=env, cwd=cwd, check=False, capture_output=quiet or capture, text=True
            )
        except FileNotFoundError:
            raise RunError(argv, 127, "not found on PATH") from None
        if proc.returncode != 0:
            raise RunError(argv, proc.returncode, output=(proc.stderr or "").strip())
        return proc.stdout if capture else None
