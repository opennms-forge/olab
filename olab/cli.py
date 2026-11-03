# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""The olab command line."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from ipaddress import IPv4Address
from pathlib import Path

import yaml

import olab
from olab.allocate import Allocation, AllocationError, allocate, release
from olab.config import Config, ConfigError, ProviderConfig, load_config
from olab.endpoints import _atomic, build_endpoints, write_endpoints
from olab.image import BASE_IMAGE
from olab.inventory import build_inventory, lab_jump_host
from olab.outside import OutsideAddressError, outside_address
from olab.run import RunError, Runner, SubprocessRunner
from olab.secrets import FILE as SECRETS_FILE
from olab.secrets import KEYS, MONITORING_KEYS, SecretsError, ensure_secrets
from olab.spec import Spec, SpecError, load_spec, monitoring_component
from olab.sshargs import split_port, ssh_common_args, ssh_direct_args
from olab.state import deployment_dir, state_root
from olab.tofu import ADMIN_USER, render_vars
from olab.web import DEFAULT_PORT, WebServer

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
    names = {p.secret_env for p in cfg.providers.values() if p.secret_env}
    return {k: v for k, v in os.environ.items() if k not in names}


def _tofu_env(cfg: Config, pcfg: ProviderConfig) -> dict[str, str]:
    env = _base_env(cfg)
    if pcfg.name == "proxmox":
        env["TF_VAR_proxmox_api_token"] = pcfg.secret()
    elif pcfg.name == "vmware":
        env["TF_VAR_vsphere_password"] = pcfg.secret()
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


def _ssh_argv(jump_host: str | None, private_key: Path, address: str) -> list[str]:
    """Return the SSH probe for `address`, through `jump_host` or straight when it is None."""
    if jump_host is None:
        args = ssh_direct_args(private_key, _known_hosts())
    else:
        args = ssh_common_args(jump_host, private_key, _known_hosts())
    return [
        "ssh",
        *args,
        "-o", "ConnectTimeout=5",
        f"{ADMIN_USER}@{address}",
        "true",
    ]  # fmt: skip


def _forget_host_keys(
    runner: Runner, alloc: Allocation, env: dict[str, str], outside: IPv4Address | None = None
) -> None:
    """Drop stale keys: a mgmt or outside address may now belong to a new VM with a new key."""
    known = _known_hosts()
    if not known.exists():
        return
    addrs = [str(node.mgmt) for node in alloc.nodes]
    if outside:
        addrs.append(str(outside))
    for addr in addrs:
        runner.run(["ssh-keygen", "-R", addr, "-f", str(known)], env=env, quiet=True)


def _wait_for_ssh(
    runner: Runner,
    spec: Spec,
    alloc: Allocation,
    pcfg: ProviderConfig,
    key: Path,
    env: dict[str, str],
    outside: IPv4Address | None = None,
) -> None:
    """Wait for SSH on every node. The monitoring VM goes first: the others sit behind it."""
    monitor = monitoring_component(spec) if outside else None
    jump = lab_jump_host(pcfg, outside)
    probes = []
    for node in alloc.nodes:
        if monitor is not None and node.component == monitor.name:
            probes.insert(0, (node, str(outside), None))
        else:
            probes.append((node, str(node.mgmt), jump))
    for node, address, via in probes:
        argv = _ssh_argv(via, key, address)
        for attempt in range(1, SSH_ATTEMPTS + 1):
            try:
                runner.run(argv, env=env, quiet=True)
                break
            except RunError as e:
                if attempt == SSH_ATTEMPTS:
                    last = f": {e.output.splitlines()[-1]}" if e.output else ""
                    raise SshWaitError(
                        f"{node.hostname} ({address}) did not accept SSH "
                        f"after {SSH_ATTEMPTS} attempts{last}"
                    ) from None
                _sleep(SSH_DELAY)


def _write_inventory(
    spec: Spec,
    alloc: Allocation,
    pcfg: ProviderConfig,
    cfg: Config,
    d: Path,
    outside: IPv4Address | None = None,
):
    # The known_hosts file is shared with the SSH wait, so accepted keys are reused.
    inv = build_inventory(spec, alloc, pcfg, cfg.ssh_private_key, _known_hosts(), outside)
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
            # The monitoring VM is reached on its outside address, not on mgmt.
            addr = h.get("outside", h["mgmt"])
            lines.append(f"  {name:<12} {h['name']:<28} {addr:<16} {ports}")
        for url in comp.get("urls", {}).values():
            lines.append(f"    {url}")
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
    if alloc is None:
        print(
            f"olab: warning: {d / 'allocation.json'} is missing or unreadable, "
            "removing the deployment without freeing addresses",
            file=sys.stderr,
        )
    cfg = None
    try:
        cfg = load_config()
    except ConfigError:
        if has_state:
            raise
    if has_state:
        pcfg = _provider(cfg, alloc.provider if alloc else None)
        tofu_env = _tofu_env(cfg, pcfg)
        chdir = f"-chdir={tofu_dir}"
        try:
            if not (tofu_dir / ".terraform").exists():
                runner.run(["tofu", chdir, "init", "-input=false"], env=tofu_env)
            runner.run(["tofu", chdir, "destroy", "-auto-approve", "-input=false"], env=tofu_env)
        except RunError as e:
            raise PartialError(
                f"{e}; deployment {name} is kept, fix the cause and re-run `olab down {name}`"
            ) from None
    if alloc is not None and cfg is not None:
        _forget_host_keys(runner, alloc, _base_env(cfg))
    # Remove the directory first: a failed rmtree must not leave a freed allocation behind.
    shutil.rmtree(d)
    if alloc is not None:
        release(name, state_root())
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
    if monitoring_component(spec) and pcfg.outside is None:
        raise ConfigError(
            "the spec has a monitoring component but the provider has no outside network",
            f"providers.{pcfg.name}.outside",
        )
    _check_outside_address(spec, pcfg)
    if pcfg.name == "proxmox" and pcfg.template_vm_id is None:
        raise ConfigError(
            "template_vm_id is not set, run `olab prepare` and set it in the config",
            "providers.proxmox.template_vm_id",
        )
    if pcfg.name == "vmware" and pcfg.template is None:
        raise ConfigError(
            "template is not set, run `olab prepare` and set it in the config",
            "providers.vmware.template",
        )
    try:
        public_key = cfg.ssh_public_key.read_text()
    except OSError as e:
        raise ConfigError(
            f"cannot read {cfg.ssh_public_key}: {e.strerror or 'I/O error'}", "ssh_public_key"
        ) from None
    _tofu_root(pcfg.name)
    site = _site_playbook()
    pool_dir = _kvm_pool_path(runner, pcfg, cfg) if pcfg.name == "kvm" else None

    alloc = allocate(spec, pcfg, state_root())
    d = deployment_dir(spec.name)
    ensure_secrets(d, KEYS + MONITORING_KEYS if monitoring_component(spec) else KEYS)
    try:
        _deploy(runner, spec, cfg, pcfg, alloc, d, public_key, tofu_env, site, pool_dir)
    except (RunError, SshWaitError, OutsideAddressError) as e:
        raise PartialError(
            f"{e}; deployment {spec.name} is partially created; "
            f"re-run `olab up` or run `olab down {spec.name}`"
        ) from None
    return 0


def _check_outside_address(spec: Spec, pcfg: ProviderConfig) -> None:
    """Refuse a fixed outside subnet that overlaps mgmt or the internal block."""
    mon = monitoring_component(spec)
    if mon is None or mon.outside is None or mon.outside.dhcp:
        return
    net = mon.outside.interface.network
    for label, block in (("mgmt", pcfg.mgmt.cidr), ("internal", pcfg.internal_cidr)):
        if net.overlaps(block):
            raise ConfigError(
                f"{mon.outside.interface} overlaps the {label} network {block}",
                f"components.{mon.name}.outside.address",
            )


def _kvm_pool_path(runner: Runner, pcfg: ProviderConfig, cfg: Config) -> str:
    """Ask the hypervisor for the directory of the storage pool.

    The libvirt provider reports a volume's backing path as absolute, so the root needs it.
    """
    host, port = split_port(pcfg.jump_host)
    argv = ["ssh", *ssh_direct_args(cfg.ssh_private_key, _known_hosts())]
    if port:
        argv += ["-p", port]
    argv += [host, "virsh", "pool-dumpxml", pcfg.storage_pool or ""]
    where = "providers.kvm.storage_pool"
    out = runner.run(argv, env=_base_env(cfg), quiet=True, capture=True)
    try:
        pool = ET.fromstring(out or "")
    except ET.ParseError:
        raise ConfigError(
            f"virsh pool-dumpxml {pcfg.storage_pool} returned no pool XML", where
        ) from None
    kind = pool.get("type")
    path = (pool.findtext("target/path") or "").strip()
    if kind not in ("dir", "fs", "netfs") or not path.startswith("/"):
        raise ConfigError(
            f"pool {pcfg.storage_pool} is type {kind!r} with path {path or 'none'}, "
            "a dir, fs or netfs pool with a target path is required",
            where,
        )
    return path


def _deploy(runner, spec, cfg, pcfg, alloc, d, public_key, tofu_env, site, pool_dir=None) -> None:
    tofu_dir = d / "tofu"
    _sync_tofu_root(pcfg.name, tofu_dir)
    tfvars = render_vars(
        spec, alloc, pcfg, public_key, ssh_private_key=cfg.ssh_private_key, pool_dir=pool_dir
    )
    _atomic(tofu_dir / TFVARS, json.dumps(tfvars, indent=2) + "\n")

    chdir = f"-chdir={tofu_dir}"
    runner.run(["tofu", chdir, "init", "-input=false"], env=tofu_env)
    runner.run(["tofu", chdir, "apply", "-auto-approve", "-input=false"], env=tofu_env)
    outside_ip = outside_address(runner, cfg, pcfg, spec, alloc, tofu_dir, tofu_env)

    inventory = _write_inventory(spec, alloc, pcfg, cfg, d, outside_ip)
    endpoints = build_endpoints(spec, alloc, pcfg, outside_ip)
    write_endpoints(endpoints, d)

    plain_env = _base_env(cfg)
    _forget_host_keys(runner, alloc, plain_env, outside_ip)
    _wait_for_ssh(runner, spec, alloc, pcfg, cfg.ssh_private_key, plain_env, outside_ip)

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


def _prepare_vars(pcfg: ProviderConfig) -> dict:
    mgmt = pcfg.mgmt
    if pcfg.name == "vmware":
        return {
            "olab_image_name": BASE_IMAGE.name,
            "olab_ova_url": BASE_IMAGE.ova_url,
            "olab_ova_sha256": BASE_IMAGE.ova_sha256,
            "olab_vsphere_server": pcfg.server,
            "olab_vsphere_user": pcfg.user,
            "olab_vsphere_password_env": pcfg.password_env,
            "olab_vsphere_insecure": pcfg.insecure,
            "olab_datacenter": pcfg.datacenter,
            "olab_cluster": pcfg.cluster,
            "olab_datastore": pcfg.datastore,
            "olab_folder": pcfg.folder,
            "olab_host": pcfg.host,
            "olab_mgmt_portgroup": mgmt.portgroup,
        }
    common = {
        "olab_image_url": BASE_IMAGE.url,
        "olab_image_sha256": BASE_IMAGE.sha256,
        "olab_image_name": BASE_IMAGE.name,
        "olab_mgmt_bridge": mgmt.bridge,
    }
    if pcfg.name == "proxmox":
        return {
            **common,
            "olab_internal_bridge": pcfg.internal_bridge,
            "olab_storage": pcfg.storage,
            "olab_vm_id_start": pcfg.vm_id_range[0],
        }
    return {
        **common,
        "olab_storage_pool": pcfg.storage_pool,
        "olab_mgmt_network": mgmt.network,
        "olab_mgmt_gateway": str(mgmt.gateway),
        "olab_mgmt_prefix": mgmt.cidr.prefixlen,
    }


def cmd_prepare(args, runner: Runner) -> int:
    cfg = load_config()
    pcfg = _provider(cfg, args.provider)
    playbook = _home() / "ansible" / f"prepare-{pcfg.name}.yml"
    if not playbook.is_file():
        raise ConfigError(f"no playbook at {playbook}, check OLAB_HOME")

    env = _ansible_env(cfg)
    if pcfg.name == "vmware":
        # vCenter is an API, not a shell host: the playbook runs here and reads the
        # password from the environment variable the config names.
        argv = ["ansible-playbook", "-i", "localhost,", "-c", "local"]
        env[pcfg.password_env] = pcfg.secret()
    else:
        # The jump host is the hypervisor itself, so connect to it directly.
        user, _, hostport = pcfg.jump_host.rpartition("@")
        host, port = split_port(hostport)
        argv = ["ansible-playbook", "-i", f"{host}:{port}," if port else f"{host},"]
        if user:
            argv += ["-u", user]
        common = ssh_direct_args(cfg.ssh_private_key, _known_hosts())
        argv += ["--ssh-common-args", shlex.join(common)]

    root = state_root()
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=root, prefix="prepare-", suffix=".json") as f:
        json.dump(_prepare_vars(pcfg), f)
        f.flush()
        argv += ["-e", f"@{f.name}", str(playbook)]
        runner.run(argv, env=env)
    return 0


def _stop(signum, frame):
    raise KeyboardInterrupt


def cmd_web(args, runner: Runner) -> int:
    if args.name:
        _existing_dir(args.name)
    server = WebServer(args.bind, args.port, state_root())
    anchor = f"#{args.name}" if args.name else ""
    print(f"olab web: http://127.0.0.1:{server.server_address[1]}/{anchor}", flush=True)
    # olab is PID 1 in the container, where SIGTERM has no default action.
    signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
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

    pr = sub.add_parser("prepare", help="ready a hypervisor once: base image, template, mgmt")
    pr.add_argument("--provider", help="provider from the config (default: default_provider)")
    pr.set_defaults(func=cmd_prepare)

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

    w = sub.add_parser("web", help="serve a page that draws a deployment")
    w.add_argument("name", nargs="?")
    w.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"(default: {DEFAULT_PORT})")
    w.add_argument(
        "--bind",
        default=os.environ.get("OLAB_WEB_BIND") or "127.0.0.1",
        help="address to listen on (default: $OLAB_WEB_BIND or 127.0.0.1)",
    )
    w.set_defaults(func=cmd_web)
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
    except (RunError, SshWaitError, OutsideAddressError, PartialError) as e:
        print(f"olab: error: {e}", file=sys.stderr)
        return 1
    return 2
