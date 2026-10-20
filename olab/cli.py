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
from olab.allocate import Allocation, AllocationError, allocate, release
from olab.config import Config, ConfigError, ProviderConfig, load_config
from olab.endpoints import _atomic, build_endpoints, write_endpoints
from olab.inventory import build_inventory
from olab.run import RunError, Runner, SubprocessRunner
from olab.secrets import FILE as SECRETS_FILE
from olab.secrets import SecretsError, ensure_secrets
from olab.spec import Spec, SpecError, load_spec
from olab.sshargs import ssh_common_args
from olab.state import deployment_dir, state_root
from olab.tofu import ADMIN_USER, render_vars

DEFAULT_HOME = Path("/opt/olab")
TFVARS = "olab.auto.tfvars.json"
SSH_ATTEMPTS = 60
SSH_DELAY = 5.0

_sleep = time.sleep


class SshWaitError(Exception):
    """A host did not accept SSH in time."""


class PartialError(Exception):
    """A step failed after the deployment was allocated."""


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


def _base_env(cfg: Config) -> dict[str, str]:
    """The inherited environment without any provider token variable."""
    names = {p.api_token_env for p in cfg.providers.values() if p.api_token_env}
    return {k: v for k, v in os.environ.items() if k not in names}


def _tofu_env(cfg: Config, pcfg: ProviderConfig) -> dict[str, str]:
    env = _base_env(cfg)
    if pcfg.name == "proxmox":
        env["TF_VAR_proxmox_api_token"] = pcfg.api_token()
    return env


def _ansible_env(cfg: Config) -> dict[str, str]:
    home = _home()
    return {
        **_base_env(cfg),
        "ANSIBLE_CONFIG": str(home / "ansible" / "ansible.cfg"),
        "ANSIBLE_COLLECTIONS_PATH": os.environ.get("OLAB_COLLECTIONS") or str(home / "collections"),
    }


def _tofu_root(provider: str) -> list[Path]:
    src = _home() / "providers" / provider
    files = sorted(src.glob("*.tf"))
    if not files:
        raise ConfigError(f"no OpenTofu root at {src}, check OLAB_HOME")
    return files


def _site_playbook() -> Path:
    site = _home() / "ansible" / "site.yml"
    if not site.is_file():
        raise ConfigError(f"no playbook at {site}, check OLAB_HOME")
    return site


def _sync_tofu_root(provider: str, dest: Path) -> None:
    """Copy the provider root's .tf files into the deployment. State and .terraform stay."""
    files = _tofu_root(provider)
    src = files[0].parent
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copyfile(f, dest / f.name)
    lock = src / ".terraform.lock.hcl"
    if lock.is_file() and not (dest / lock.name).exists():
        shutil.copyfile(lock, dest / lock.name)


def _ssh_argv(pcfg: ProviderConfig, private_key: Path, address: str) -> list[str]:
    return [
        "ssh",
        *ssh_common_args(pcfg.jump_host, private_key, _known_hosts()),
        "-o", "ConnectTimeout=5",
        f"{ADMIN_USER}@{address}",
        "true",
    ]  # fmt: skip


def _forget_host_keys(runner: Runner, alloc: Allocation, env: dict[str, str]) -> None:
    """Drop stale keys: a mgmt address may now belong to a new VM with a new key."""
    known = _known_hosts()
    if not known.exists():
        return
    for node in alloc.nodes:
        runner.run(["ssh-keygen", "-R", str(node.mgmt), "-f", str(known)], env=env, quiet=True)


def _wait_for_ssh(
    runner: Runner, alloc: Allocation, pcfg: ProviderConfig, key: Path, env: dict[str, str]
) -> None:
    for node in alloc.nodes:
        argv = _ssh_argv(pcfg, key, str(node.mgmt))
        for attempt in range(1, SSH_ATTEMPTS + 1):
            try:
                runner.run(argv, env=env, quiet=True)
                break
            except RunError as e:
                if attempt == SSH_ATTEMPTS:
                    last = f": {e.output.splitlines()[-1]}" if e.output else ""
                    raise SshWaitError(
                        f"{node.hostname} ({node.mgmt}) did not accept SSH "
                        f"after {SSH_ATTEMPTS} attempts{last}"
                    ) from None
                _sleep(SSH_DELAY)


def _write_inventory(spec: Spec, alloc: Allocation, pcfg: ProviderConfig, cfg: Config, d: Path):
    # The known_hosts file is shared with the SSH wait, so accepted keys are reused.
    inv = build_inventory(spec, alloc, pcfg, cfg.ssh_private_key, _known_hosts())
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


def _existing_dir(name: str) -> Path:
    d = state_root() / "deployments" / name
    if "/" in name or name.startswith(".") or not d.is_dir():
        raise ConfigError(f"no deployment {name}")
    return d


def _read_alloc(d: Path) -> Allocation | None:
    try:
        return Allocation.from_json(json.loads((d / "allocation.json").read_text()))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cmd_down(args, runner: Runner) -> int:
    name = args.name
    d = _existing_dir(name)
    alloc = _read_alloc(d)
    tofu_dir = d / "tofu"
    state = tofu_dir / "terraform.tfstate"
    has_state = state.is_file() and state.stat().st_size > 0
    cfg = None
    if alloc is None:
        print(
            f"olab: warning: {d / 'allocation.json'} is missing or unreadable, "
            "removing the deployment without freeing addresses",
            file=sys.stderr,
        )
    try:
        cfg = load_config()
    except ConfigError:
        if has_state:
            raise
    if cfg is not None and (alloc is not None or has_state):
        pcfg = _provider(cfg, alloc.provider if alloc else None)
        tofu_env = _tofu_env(cfg, pcfg)
        if has_state:
            chdir = f"-chdir={tofu_dir}"
            try:
                if not (tofu_dir / ".terraform").exists():
                    runner.run(["tofu", chdir, "init", "-input=false"], env=tofu_env)
                runner.run(
                    ["tofu", chdir, "destroy", "-auto-approve", "-input=false"], env=tofu_env
                )
            except RunError as e:
                raise PartialError(
                    f"{e}; deployment {name} is kept, fix the cause and re-run `olab down {name}`"
                ) from None
    if alloc is not None and cfg is not None:
        _forget_host_keys(runner, alloc, _base_env(cfg))
    if alloc is not None:
        release(name, state_root())
    shutil.rmtree(d)
    print(f"{name} is down")
    return 0


def cmd_show(args, runner: Runner) -> int:
    if args.name:
        d = _existing_dir(args.name)
        print(_summary(_load_endpoints(d, args.name)))
        return 0
    base = state_root() / "deployments"
    for d in sorted(p for p in base.iterdir() if p.is_dir()) if base.is_dir() else []:
        alloc = _read_alloc(d)
        if alloc is None:
            print(f"{d.name} (unreadable)")
            continue
        addrs = ", ".join(str(n.mgmt) for n in alloc.nodes)
        print(f"{d.name:<20} {alloc.provider:<10} {len(alloc.nodes)} nodes  {addrs}")
    return 0


def _load_endpoints(d: Path, name: str) -> dict:
    try:
        return json.loads((d / "endpoints.json").read_text())
    except (OSError, ValueError):
        raise ConfigError(f"no endpoints for {name}, run `olab up` first") from None


def cmd_endpoints(args, runner: Runner) -> int:
    d = _existing_dir(args.name)
    data = _load_endpoints(d, args.name)
    if args.format == "yaml":
        print(yaml.safe_dump(data, sort_keys=False), end="")
    else:
        print(json.dumps(data, indent=2))
    return 0


def cmd_up(args, runner: Runner) -> int:
    spec = load_spec(Path(args.file))
    for i, pb in enumerate(spec.post_deploy):
        if not pb.is_file():
            raise SpecError(f"post_deploy[{i}]", f"playbook {pb} not found")
    cfg = load_config()
    pcfg = _provider(cfg, args.provider)
    tofu_env = _tofu_env(cfg, pcfg)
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
    _tofu_root(pcfg.name)
    site = _site_playbook()

    alloc = allocate(spec, pcfg, state_root())
    d = deployment_dir(spec.name)
    ensure_secrets(d)
    try:
        _deploy(runner, spec, cfg, pcfg, alloc, d, public_key, tofu_env, site)
    except (RunError, SshWaitError) as e:
        raise PartialError(
            f"{e}; deployment {spec.name} is partially created; "
            f"re-run `olab up` or run `olab down {spec.name}`"
        ) from None
    return 0


def _deploy(runner, spec, cfg, pcfg, alloc, d, public_key, tofu_env, site) -> None:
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

    plain_env = _base_env(cfg)
    _forget_host_keys(runner, alloc, plain_env)
    _wait_for_ssh(runner, alloc, pcfg, cfg.ssh_private_key, plain_env)

    secrets_arg = f"@{d / SECRETS_FILE}"
    play = ["ansible-playbook", "-i", str(inventory)]
    env = _ansible_env(cfg)
    runner.run([*play, str(site), "-e", secrets_arg], env=env)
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

    dn = sub.add_parser("down", help="destroy a deployment and free its addresses")
    dn.add_argument("name")
    dn.set_defaults(func=cmd_down)

    sh = sub.add_parser("show", help="list deployments, or show one")
    sh.add_argument("name", nargs="?")
    sh.set_defaults(func=cmd_show)

    e = sub.add_parser("endpoints", help="print a deployment's endpoints file")
    e.add_argument("name")
    e.add_argument("--format", choices=["json", "yaml"], default="json")
    e.set_defaults(func=cmd_endpoints)
    return p


def main(argv: list[str] | None = None, runner: Runner | None = None) -> int:
    args = _parser().parse_args(argv)
    runner = runner or SubprocessRunner()
    try:
        return args.func(args, runner)
    except SpecError as e:
        print(f"olab: error: {getattr(args, 'file', '')}: {e}", file=sys.stderr)
    except (ConfigError, AllocationError, SecretsError) as e:
        print(f"olab: error: {e}", file=sys.stderr)
    except (RunError, SshWaitError, PartialError) as e:
        print(f"olab: error: {e}", file=sys.stderr)
        return 1
    return 2
