# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Run external commands (tofu, ssh, ansible-playbook)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Protocol


class RunError(Exception):
    """A command failed. The message names the program and exit code, never the environment."""

    def __init__(self, argv: list[str], returncode: int, reason: str = "") -> None:
        super().__init__(argv[0], returncode)
        self.argv = list(argv)
        self.returncode = returncode
        self.reason = reason

    def __str__(self) -> str:
        if self.reason:
            return f"{self.argv[0]}: {self.reason}"
        return f"{self.argv[0]} exited with code {self.returncode}"


class Runner(Protocol):
    def run(
        self, argv: list[str], env: dict[str, str] | None = None, cwd: Path | None = None
    ) -> None:
        """Run argv. `env` holds variables added to the inherited environment.

        Raises RunError when the command fails.
        """


class SubprocessRunner:
    """Run commands with stdout and stderr streamed to the terminal."""

    def run(
        self, argv: list[str], env: dict[str, str] | None = None, cwd: Path | None = None
    ) -> None:
        full_env = {**os.environ, **env} if env else None
        try:
            proc = subprocess.run(argv, env=full_env, cwd=cwd, check=False)
        except FileNotFoundError:
            raise RunError(argv, 127, "not found on PATH") from None
        if proc.returncode != 0:
            raise RunError(argv, proc.returncode)
