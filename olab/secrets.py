# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Per-deployment generated passwords, kept in secrets.json (mode 0600)."""

from __future__ import annotations

import json
import os
import secrets
import tempfile
from pathlib import Path

FILE = "secrets.json"
KEYS = ("postgres_password", "opennms_datasource_db_password")


def ensure_secrets(dir: Path) -> dict[str, str]:
    """Return the deployment's secrets, generating any that are missing."""
    path = Path(dir) / FILE
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        data = {}
    missing = [k for k in KEYS if k not in data]
    if not missing:
        return data
    for k in missing:
        data[k] = secrets.token_urlsafe(24)
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp creates the file with mode 0600.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".secrets-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return data
