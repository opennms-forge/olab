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
from olab.checks import DEFAULT_PASSWORD_ENV, CheckResult, key
from olab.config import DEFAULT_CONFIG, Config, ConfigError, ProviderConfig, _key_path, load_config
from olab.endpoints import _atomic
from olab.libvirt_host import kvm_pool_path
from olab.run import RunError, Runner
from olab.spec import SpecError, load_spec
from olab.state import state_root
from olab.tofu import render_vars

TOP_KEYS = ("ssh_public_key", "ssh_private_key", "default_provider")
KEPT_PROXMOX_KEYS = ("numa", "outside", "template_vm_id")
# What the wizard does not edit, so a re-save keeps it from the old section.
KEPT_KEYS = {"proxmox": KEPT_PROXMOX_KEYS, "kvm": ("numa", "outside"), "vmware": ("outside",)}
SSH_DIR_MESSAGE = "keep the key under ~/.ssh so the container can reach it"
REHEARSE_LINES = 20
# The Proxmox token variable when the config names none.
DEFAULT_TOKEN_ENV = "PROXMOX_VE_API_TOKEN"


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


def merge(old: dict, provider: str, section: dict, top: dict) -> dict:
    """Return `old` with the provider's section replaced and the top-level keys set."""
    new = copy.deepcopy(old)
    for name in TOP_KEYS:
        if name in top:
            new[name] = top[name]
    providers = new.get("providers")
    if not isinstance(providers, dict):
        providers = new["providers"] = {}
    old_section = providers.get(provider)
    merged = copy.deepcopy(section)
    if isinstance(old_section, dict):
        for name in KEPT_KEYS.get(provider, ()):
            if name not in merged and name in old_section:
                merged[name] = old_section[name]
    providers[provider] = merged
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


def rehearse(
    cfg: Config,
    pcfg: ProviderConfig,
    secret: str | None,
    runner: Runner,
    env: dict[str, str] | None = None,
) -> CheckResult:
    """Plan, and never apply, one VM in a temporary directory.

    `secret` is the Proxmox token or the vCenter password; it goes in tofu's env only.
    KVM needs no secret: tofu reaches the host over ssh, and the storage pool's
    directory is asked of the host first. `env` is the environment without any secret
    variable; by default the process environment without the config's secret
    variables and the default ones.
    """
    # Imported here: olab.cli imports olab.web, which imports this module.
    from olab.cli import TFVARS, _base_env, _sync_tofu_root

    where = key(pcfg.name, "")[:-1]
    if pcfg.name not in ("proxmox", "kvm", "vmware"):
        return CheckResult(where, "fail", "rehearse supports proxmox, kvm and vmware")
    if pcfg.name == "proxmox" and not secret:
        return CheckResult(where, "fail", "paste the token first")
    if pcfg.name == "vmware" and not secret:
        return CheckResult(where, "fail", "paste the password first")
    try:
        public_key = cfg.ssh_public_key.read_text()
    except OSError as e:
        return CheckResult("ssh_public_key", "fail", e.strerror or "I/O error")
    if env is None:
        defaults = (DEFAULT_TOKEN_ENV, DEFAULT_PASSWORD_ENV)
        env = {k: v for k, v in _base_env(cfg).items() if k not in defaults}
    env = dict(env)
    pool_dir = None
    if pcfg.name == "kvm":
        try:
            pool_dir = kvm_pool_path(runner, pcfg, cfg, state_root() / "known_hosts", env)
        except ConfigError as e:
            return CheckResult(where, "fail", str(e))
        except RunError as e:
            return CheckResult(where, "fail", f"virsh pool-dumpxml failed: {e}")
    elif pcfg.name == "vmware":
        env["TF_VAR_vsphere_password"] = secret
    else:
        env["TF_VAR_proxmox_api_token"] = secret
    with tempfile.TemporaryDirectory() as tmp:
        tofu_dir = Path(tmp) / "tofu"
        try:
            spec = load_spec(resources.files("olab").joinpath("static/rehearse.yml"))
            alloc = allocate(spec, pcfg, Path(tmp) / "state")
            _sync_tofu_root(pcfg.name, tofu_dir)
        except (AllocationError, SpecError, ConfigError) as e:
            return CheckResult(where, "fail", str(e))
        tfvars = render_vars(
            spec,
            alloc,
            pcfg,
            public_key,
            ssh_private_key=cfg.ssh_private_key,
            pool_dir=pool_dir,
        )
        _atomic(tofu_dir / TFVARS, json.dumps(tfvars, indent=2) + "\n")
        for step in ("init", "plan"):
            try:
                runner.run(
                    ["tofu", f"-chdir={tofu_dir}", step, "-input=false"], env=env, quiet=True
                )
            except RunError as e:
                tail = "\n".join(e.output.splitlines()[-REHEARSE_LINES:])
                if secret:
                    tail = tail.replace(secret, "***")
                return CheckResult(where, "fail", f"tofu {step} failed: {tail}")
    return CheckResult(where, "pass", "tofu plan succeeded for one VM")
