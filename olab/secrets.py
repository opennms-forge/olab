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
MONITORING_KEYS = ("grafana_admin_password", "pgadmin_admin_password")


class SecretsError(Exception):
    """secrets.json exists but cannot be used."""


def _read(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise SecretsError(f"{path}: unreadable secrets file, fix or remove it") from None
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        raise SecretsError(f"{path}: must be a JSON object of strings, fix or remove it")
    os.chmod(path, 0o600)
    return data


def _password() -> str:
    """A random password that does not start with '-'.

    Tools such as OpenNMS's scvcli take passwords as positional arguments and read a
    leading dash as an option (#62).
    """
    while True:
        value = secrets.token_urlsafe(24)
        if not value.startswith("-"):
            return value


def new_secrets(keys: tuple[str, ...] = KEYS) -> dict[str, str]:
    """A fresh random password for each key, kept nowhere."""
    return {k: _password() for k in keys}


def ensure_secrets(dir: Path, keys: tuple[str, ...] = KEYS) -> dict[str, str]:
    """Return the deployment's secrets, generating any that are missing."""
    path = Path(dir) / FILE
    data = _read(path)
    missing = tuple(k for k in keys if k not in data)
    if not missing:
        return data
    data |= new_secrets(missing)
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
