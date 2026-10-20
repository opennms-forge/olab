# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""The olab command line."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

import yaml

import olab
from olab.allocate import Allocation, AllocationError, allocate
from olab.config import Config, ConfigError, ProviderConfig, load_config
from olab.endpoints import _atomic, build_endpoints, write_endpoints
from olab.inventory import build_inventory
from olab.run import RunError, Runner, SubprocessRunner
from olab.secrets import FILE as SECRETS_FILE
from olab.secrets import ensure_secrets
from olab.spec import Spec, SpecError, load_spec
from olab.state import deployment_dir, state_root
from olab.tofu import ADMIN_USER, render_vars

DEFAULT_HOME = Path("/opt/olab")
TFVARS = "olab.auto.tfvars.json"
SSH_ATTEMPTS = 60
SSH_DELAY = 5.0

_sleep = time.sleep


class SshWaitError(Exception):
    """A host did not accept SSH in time."""


def _home() -> Path:
    return Path(os.environ.get("OLAB_HOME") or DEFAULT_HOME)


def _known_hosts() -> Path:
    return state_root() / "known_hosts"


def _node_count(spec: Spec) -> int:
    return sum(c.count for c in spec.components.values())


def cmd_validate(args, runner: Runner) -> int:
    spec = load_spec(Path(args.file))
    print(f"{spec.name}: {_node_count(spec)} nodes")
    return 0


def _provider(cfg: Config, name: str | None) -> ProviderConfig:
    name = name or cfg.default_provider
    if name is None:
        raise ConfigError("no provider given, pass --provider or set default_provider")
    return cfg.provider(name)


def _tofu_env(pcfg: ProviderConfig) -> dict[str, str]:
    env = {}
    if pcfg.name == "proxmox":
        env["TF_VAR_proxmox_api_token"] = pcfg.api_token()
    if os.environ.get("TF_PLUGIN_CACHE_DIR"):
        env["TF_PLUGIN_CACHE_DIR"] = os.environ["TF_PLUGIN_CACHE_DIR"]
    return env


def _ansible_env() -> dict[str, str]:
    home = _home()
    return {
        "ANSIBLE_CONFIG": str(home / "ansible" / "ansible.cfg"),
        "ANSIBLE_COLLECTIONS_PATH": os.environ.get("OLAB_COLLECTIONS") or str(home / "collections"),
    }


def _sync_tofu_root(provider: str, dest: Path) -> None:
    """Copy the provider root's .tf files into the deployment. State and .terraform stay."""
    src = _home() / "providers" / provider
    files = sorted(src.glob("*.tf"))
    if not files:
        raise ConfigError(f"no OpenTofu root at {src}, check OLAB_HOME")
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copyfile(f, dest / f.name)
    lock = src / ".terraform.lock.hcl"
    if lock.is_file() and not (dest / lock.name).exists():
        shutil.copyfile(lock, dest / lock.name)


def _ssh_argv(pcfg: ProviderConfig, private_key: Path, address: str) -> list[str]:
    return [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=5",
        "-o", f"ProxyJump={pcfg.jump_host}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", f"UserKnownHostsFile={_known_hosts()}",
        "-i", str(private_key),
        f"{ADMIN_USER}@{address}",
        "true",
    ]  # fmt: skip


def _wait_for_ssh(runner: Runner, alloc: Allocation, pcfg: ProviderConfig, key: Path) -> None:
    for node in alloc.nodes:
        argv = _ssh_argv(pcfg, key, str(node.mgmt))
        for attempt in range(1, SSH_ATTEMPTS + 1):
            try:
                runner.run(argv)
                break
            except RunError:
                if attempt == SSH_ATTEMPTS:
                    raise SshWaitError(
                        f"{node.hostname} ({node.mgmt}) did not accept SSH "
                        f"after {SSH_ATTEMPTS} attempts"
                    ) from None
                _sleep(SSH_DELAY)


def _write_inventory(spec: Spec, alloc: Allocation, pcfg: ProviderConfig, cfg: Config, d: Path):
    inv = build_inventory(spec, alloc, pcfg, cfg.ssh_private_key)
    # Reuse the host keys accepted while waiting for SSH.
    for host in inv["all"]["hosts"].values():
        host["ansible_ssh_common_args"] += f" -o UserKnownHostsFile={_known_hosts()}"
    path = d / "inventory.yml"
    _atomic(path, yaml.safe_dump(inv, sort_keys=False))
    return path


def _summary(data: dict) -> str:
    lines = [
        f"{data['deployment']} is up on {data['provider']} (jump host {data['jump_host']})",
    ]
    for name, comp in data["components"].items():
        ports = ", ".join(f"{k} {v}" for k, v in comp["ports"].items())
        for h in comp["hosts"]:
            lines.append(f"  {name:<12} {h['name']:<28} {h['mgmt']:<16} {ports}")
    return "\n".join(lines)


def cmd_up(args, runner: Runner) -> int:
    spec = load_spec(Path(args.file))
    for i, pb in enumerate(spec.post_deploy):
        if not pb.is_file():
            raise SpecError(f"post_deploy[{i}]", f"playbook {pb} not found")
    cfg = load_config()
    pcfg = _provider(cfg, args.provider)
    tofu_env = _tofu_env(pcfg)
    if pcfg.name == "proxmox" and pcfg.template_vm_id is None:
        raise ConfigError(
            "template_vm_id is not set, run `olab prepare` and set it in the config",
            "providers.proxmox.template_vm_id",
        )
    try:
        public_key = cfg.ssh_public_key.read_text()
    except OSError as e:
        raise ConfigError(
            f"cannot read {cfg.ssh_public_key}: {e.strerror or 'I/O error'}", "ssh_public_key"
        ) from None

    alloc = allocate(spec, pcfg, state_root())
    d = deployment_dir(spec.name)
    ensure_secrets(d)
    tofu_dir = d / "tofu"
    _sync_tofu_root(pcfg.name, tofu_dir)
    tfvars = render_vars(spec, alloc, pcfg, public_key, ssh_private_key=cfg.ssh_private_key)
    _atomic(tofu_dir / TFVARS, json.dumps(tfvars, indent=2) + "\n")

    chdir = f"-chdir={tofu_dir}"
    runner.run(["tofu", chdir, "init", "-input=false"], env=tofu_env)
    runner.run(["tofu", chdir, "apply", "-auto-approve", "-input=false"], env=tofu_env)

    inventory = _write_inventory(spec, alloc, pcfg, cfg, d)
    endpoints = build_endpoints(spec, alloc, pcfg)
    write_endpoints(endpoints, d)

    _wait_for_ssh(runner, alloc, pcfg, cfg.ssh_private_key)

    secrets_arg = f"@{d / SECRETS_FILE}"
    play = ["ansible-playbook", "-i", str(inventory)]
    env = _ansible_env()
    runner.run([*play, str(_home() / "ansible" / "site.yml"), "-e", secrets_arg], env=env)
    for pb in spec.post_deploy:
        runner.run(
            [
                *play,
                "-e", secrets_arg,
                "-e", f"olab_endpoints_file={d / 'endpoints.json'}",
                str(pb),
            ],
            env=env,
        )  # fmt: skip

    print(_summary(endpoints))
    return 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="olab", description=olab.__doc__)
    p.add_argument("--version", action="version", version=f"olab {olab.__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="check a spec file")
    v.add_argument("-f", "--file", required=True, help="spec file")
    v.set_defaults(func=cmd_validate)

    u = sub.add_parser("up", help="create or update a deployment")
    u.add_argument("-f", "--file", required=True, help="spec file")
    u.add_argument("--provider", help="provider from the config (default: default_provider)")
    u.set_defaults(func=cmd_up)
    return p


def main(argv: list[str] | None = None, runner: Runner | None = None) -> int:
    args = _parser().parse_args(argv)
    runner = runner or SubprocessRunner()
    try:
        return args.func(args, runner)
    except SpecError as e:
        print(f"olab: error: {getattr(args, 'file', '')}: {e}", file=sys.stderr)
    except (ConfigError, AllocationError) as e:
        print(f"olab: error: {e}", file=sys.stderr)
    except (RunError, SshWaitError) as e:
        print(f"olab: error: {e}", file=sys.stderr)
        return 1
    return 2
