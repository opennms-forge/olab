# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Read, merge, diff and save the config for the setup wizard. Knows nothing about HTTP."""

from __future__ import annotations

import copy
import difflib
import json
import os
import shutil
import tempfile
from datetime import datetime

# olab requires Python >= 3.12, so the Python 3.7 compatibility rule does not apply.
# nosemgrep: python.lang.compatibility.python37.python37-compatibility-importlib2
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from olab.allocate import AllocationError, allocate
from olab.checks import CheckResult
from olab.config import DEFAULT_CONFIG, Config, ConfigError, ProviderConfig, _key_path, load_config
from olab.endpoints import _atomic
from olab.run import RunError, Runner
from olab.spec import SpecError, load_spec
from olab.tofu import render_vars

TOP_KEYS = ("ssh_public_key", "ssh_private_key", "default_provider")
KEPT_PROXMOX_KEYS = ("numa", "outside", "template_vm_id")
SSH_DIR_MESSAGE = "keep the key under ~/.ssh so the container can reach it"
REHEARSE_KEY = "providers.proxmox"
REHEARSE_LINES = 20


def config_file() -> Path:
    return Path(os.environ.get("OLAB_CONFIG") or DEFAULT_CONFIG).expanduser()


def _error(e: ConfigError) -> dict[str, str]:
    return {"path": e.path, "message": e.message}


def current(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False, "raw": {}, "error": None, "providers": []}
    try:
        raw = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError):
        raw = None
    if not isinstance(raw, dict):
        raw = {}
    try:
        load_config(path)
        error = None
    except ConfigError as e:
        error = _error(e)
    providers = raw.get("providers", {})
    names = list(providers) if isinstance(providers, dict) else []
    return {"exists": True, "raw": raw, "error": error, "providers": names}


def render(raw: dict) -> str:
    return yaml.safe_dump(raw, sort_keys=False, allow_unicode=True)


def merge(old: dict, proxmox: dict, top: dict) -> dict:
    new = copy.deepcopy(old)
    for key in TOP_KEYS:
        if key in top:
            new[key] = top[key]
    providers = new.get("providers")
    if not isinstance(providers, dict):
        providers = new["providers"] = {}
    old_pve = providers.get("proxmox")
    pve = copy.deepcopy(proxmox)
    if isinstance(old_pve, dict):
        for key in KEPT_PROXMOX_KEYS:
            if key not in pve and key in old_pve:
                pve[key] = old_pve[key]
    providers["proxmox"] = pve
    return new


def key_in_ssh_dir(value: str) -> bool:
    home = Path(os.environ.get("OLAB_HOST_HOME") or Path.home())
    return _key_path(value).is_relative_to(home / ".ssh")


def _validate(new: dict) -> dict[str, str] | None:
    key = new.get("ssh_private_key")
    if isinstance(key, str) and not key_in_ssh_dir(key):
        return {"path": "ssh_private_key", "message": SSH_DIR_MESSAGE}
    with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=True) as tmp:
        tmp.write(render(new))
        tmp.flush()
        try:
            load_config(Path(tmp.name))
        except ConfigError as e:
            return _error(e)
    return None


def plan_save(path: Path, new: dict) -> dict:
    old_text = path.read_text() if path.exists() else ""
    new_text = render(new)
    diff = difflib.unified_diff(
        old_text.splitlines(keepends=True),
        new_text.splitlines(keepends=True),
        fromfile=str(path),
        tofile=str(path),
    )
    return {"diff": "".join(diff), "changed": new_text != old_text, "error": _validate(new)}


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%dT%H%M%S")


def _backup_name(path: Path) -> str:
    """`<path>.<stamp>`, or `<path>.<stamp>-<n>` when a save in the same second took it."""
    base = f"{path}.{_stamp()}"
    backup, n = base, 0
    while os.path.exists(backup):
        n += 1
        backup = f"{base}-{n}"
    return backup


def save(path: Path, new: dict) -> dict:
    plan = plan_save(path, new)
    if plan["error"]:
        raise ConfigError(plan["error"]["message"], plan["error"]["path"])
    if not plan["changed"]:
        return {"written": False, "backup": None}
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.exists():
        backup = _backup_name(path)
        shutil.copy2(path, backup)
    _atomic(path, render(new))
    os.chmod(path, 0o600)
    return {"written": True, "backup": backup}


def rehearse(cfg: Config, pcfg: ProviderConfig, token: str, runner: Runner) -> CheckResult:
    """Plan, and never apply, one VM in a temporary directory with the token in the env only."""
    # Imported here: olab.cli imports olab.web, which imports this module.
    from olab.cli import TFVARS, _base_env, _sync_tofu_root

    if pcfg.name != "proxmox":
        return CheckResult(REHEARSE_KEY, "fail", "rehearse supports Proxmox only")
    try:
        public_key = cfg.ssh_public_key.read_text()
    except OSError as e:
        return CheckResult("ssh_public_key", "fail", e.strerror or "I/O error")
    env = {**_base_env(cfg), "TF_VAR_proxmox_api_token": token}
    with tempfile.TemporaryDirectory() as tmp:
        tofu_dir = Path(tmp) / "tofu"
        try:
            spec = load_spec(resources.files("olab").joinpath("static/rehearse.yml"))
            alloc = allocate(spec, pcfg, Path(tmp) / "state")
            _sync_tofu_root(pcfg.name, tofu_dir)
        except (AllocationError, SpecError, ConfigError) as e:
            return CheckResult(REHEARSE_KEY, "fail", str(e))
        tfvars = render_vars(spec, alloc, pcfg, public_key, ssh_private_key=cfg.ssh_private_key)
        _atomic(tofu_dir / TFVARS, json.dumps(tfvars, indent=2) + "\n")
        for step in ("init", "plan"):
            try:
                runner.run(
                    ["tofu", f"-chdir={tofu_dir}", step, "-input=false"], env=env, quiet=True
                )
            except RunError as e:
                tail = "\n".join(e.output.splitlines()[-REHEARSE_LINES:]).replace(token, "***")
                return CheckResult(REHEARSE_KEY, "fail", f"tofu {step} failed: {tail}")
    return CheckResult(REHEARSE_KEY, "pass", "tofu plan succeeded for one VM")
