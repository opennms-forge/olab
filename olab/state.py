# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Where olab finds its install tree and keeps its state."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_HOME = Path("/opt/olab")
DEFAULT_STATE_DIR = Path("~/.local/share/olab")


def olab_home() -> Path:
    """The install tree with the OpenTofu roots and the playbooks: OLAB_HOME, or /opt/olab."""
    return Path(os.environ.get("OLAB_HOME") or DEFAULT_HOME)


def state_root() -> Path:
    return Path(os.environ.get("OLAB_STATE_DIR") or DEFAULT_STATE_DIR).expanduser()


def known_hosts() -> Path:
    """The SSH known_hosts file all deployments share."""
    return state_root() / "known_hosts"


def deployment_dir(name: str) -> Path:
    """Return <state root>/deployments/<name>/, creating it."""
    path = state_root() / "deployments" / name
    path.mkdir(parents=True, exist_ok=True)
    return path
