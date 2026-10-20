# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for the CLI tests."""

from pathlib import Path

import yaml

from olab.run import RunError

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "first-lab.yml"
EXAMPLE = ROOT / "docs" / "config.example.yml"
TOKEN = "olab-test-token-9f3a1c"


class FakeRunner:
    def __init__(self, fail_on: str | None = None):
        self.calls: list[tuple[list[str], dict | None, Path | None]] = []
        self.fail_on = fail_on

    def run(self, argv, env=None, cwd=None, *, quiet=False):
        self.calls.append((list(argv), env, cwd))
        if self.fail_on and argv[0] == self.fail_on:
            raise RunError(argv, 3)

    def argv0s(self):
        return [a[0] for a, _, _ in self.non_ssh()]

    def non_ssh(self):
        return [c for c in self.calls if c[0][0] not in ("ssh", "ssh-keygen")]


def _spec(tmp_path, **changes):
    data = yaml.safe_load(FIXTURE.read_text())
    data.update(changes)
    path = tmp_path / "spec" / "lab.yml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(data))
    return path
