# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Per-deployment state directory."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_STATE_DIR = Path("~/.local/share/olab")


def state_root() -> Path:
    return Path(os.environ.get("OLAB_STATE_DIR") or DEFAULT_STATE_DIR).expanduser()


def deployment_dir(name: str) -> Path:
    """Return <state root>/deployments/<name>/, creating it."""
    path = state_root() / "deployments" / name
    path.mkdir(parents=True, exist_ok=True)
    return path
