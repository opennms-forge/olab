# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""The olab command line."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import signal
import sys
import tempfile
import time
from ipaddress import IPv4Address
from pathlib import Path

import yaml

from olab import __doc__ as olab_doc
from olab import __version__, compose
from olab.allocate import Allocation, AllocationError, allocate, allocate_compose, release
from olab.checks import VSPHERE_PASSWORD_ENV, VSPHERE_USER, check_step, gate
from olab.config import DEFAULT_CONFIG, Config, ConfigError, ProviderConfig, load_config
from olab.endpoints import build_endpoints, write_endpoints
from olab.engine import engine_subnets
from olab.files import write_atomic
from olab.image import BASE_IMAGE
from olab.inventory import build_inventory, lab_jump_host
from olab.libvirt_host import kvm_pool_path
from olab.outside import OutsideAddressError, outside_address
from olab.results import failed
from olab.run import RunError, Runner, SubprocessRunner
from olab.secrets import FILE as SECRETS_FILE
from olab.secrets import KEYS, MONITORING_KEYS, SecretsError, ensure_secrets
from olab.spec import (
    Component,
    Spec,
    SpecError,
    gateway_component,
    load_spec,
    monitoring_component,
)
from olab.sshargs import SSH_ATTEMPTS, SSH_DELAY, split_port, ssh_common_args, ssh_direct_args
from olab.state import deployment_dir, known_hosts, olab_home, state_root
from olab.tofu import (
    ADMIN_USER,
    DHCP_WAIT_MINUTES,
    TFVARS,
    render_vars,
    sync_tofu_root,
    tofu_root,
)
from olab.web import DEFAULT_PORT, WebServer, list_deployments

# The VM resource of each provider root, for a targeted apply of the gateway.
VM_RESOURCES = {
    "proxmox": "proxmox_virtual_environment_vm.vm",
    "kvm": "libvirt_domain.vm",
    "vmware": "vsphere_virtual_machine.vm",
}
# cloud-init's exit code reports warnings too, so the unit alone decides readiness.
GATEWAY_READY = "cloud-init status --wait >/dev/null; systemctl is-active olab-gateway.service"

_sleep = time.sleep


class SshWaitError(Exception):
    """A host did not accept SSH in time."""


class PartialError(Exception):
    """A step failed after the deployment was allocated."""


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


def _tofu_env(cfg: Config, pcfg: ProviderConfig) -> dict[str, str]:
    env = cfg.base_env()
    if pcfg.name == "proxmox":
        env["TF_VAR_proxmox_api_token"] = pcfg.secret()
    elif pcfg.name == "vmware":
        env["TF_VAR_vsphere_password"] = pcfg.secret()
    return env


def _ansible_env(cfg: Config) -> dict[str, str]:
    home = olab_home()
    return {
        **cfg.base_env(),
        "ANSIBLE_CONFIG": str(home / "ansible" / "ansible.cfg"),
        "ANSIBLE_COLLECTIONS_PATH": os.environ.get("OLAB_COLLECTIONS") or str(home / "collections"),
    }


def _site_playbook() -> Path:
    site = olab_home() / "ansible" / "site.yml"
    if not site.is_file():
        raise ConfigError(f"no playbook at {site}, check OLAB_HOME")
    return site


def _vm_resource(provider: str, key: str) -> str:
    return f'{VM_RESOURCES[provider]}["{key}"]'


def _ssh_argv(
    jump_host: str | None, private_key: Path, address: str, command: str = "true"
) -> list[str]:
    """Return the SSH probe for `address`, through `jump_host` or straight when it is None."""
    if jump_host is None:
        args = ssh_direct_args(private_key, known_hosts())
    else:
        args = ssh_common_args(jump_host, private_key, known_hosts())
    return [
        "ssh",
        *args,
        "-o", "ConnectTimeout=5",
        f"{ADMIN_USER}@{address}",
        command,
    ]  # fmt: skip


def _forget_host_keys(
    runner: Runner, alloc: Allocation, env: dict[str, str], outside: IPv4Address | None = None
) -> None:
    """Drop stale keys: a mgmt or outside address may now belong to a new VM with a new key."""
    known = known_hosts()
    if not known.exists():
        return
    addrs = [str(node.mgmt) for node in alloc.nodes if node.mgmt is not None]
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
    """Wait for SSH on every node. The gateway goes first: the others sit behind it."""
    gateway = gateway_component(spec) if outside else None
    jump = lab_jump_host(pcfg, outside)
    probes = []
    for node in alloc.nodes:
        if gateway is not None and node.component == gateway.name:
            probes.insert(0, (node, str(outside), None))
        else:
            probes.append((node, str(node.mgmt), jump))
    for node, address, via in probes:
        _retry_ssh(
            runner,
            _ssh_argv(via, key, address),
            env,
            f"{node.hostname} ({address}) did not accept SSH",
        )


def _wait_for_gateway(
    runner: Runner, hostname: str, outside: IPv4Address, key: Path, env: dict[str, str]
) -> None:
    """Wait until the gateway's first boot has set up NAT, forward and DNS for the lab."""
    _retry_ssh(
        runner,
        _ssh_argv(None, key, str(outside), GATEWAY_READY),
        env,
        f"gateway {hostname} ({outside}) is reachable but its NAT never came up",
    )


def _retry_ssh(runner: Runner, argv: list[str], env: dict[str, str], failure: str) -> None:
    """Run `argv` until it succeeds, or raise SshWaitError with `failure` and the last line."""
    for attempt in range(1, SSH_ATTEMPTS + 1):
        try:
            runner.run(argv, env=env, quiet=True)
            return
        except RunError as e:
            if attempt == SSH_ATTEMPTS:
                last = f": {e.output.splitlines()[-1]}" if e.output else ""
                raise SshWaitError(f"{failure} after {SSH_ATTEMPTS} attempts{last}") from None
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
    inv = build_inventory(spec, alloc, pcfg, cfg.ssh_private_key, known_hosts(), outside)
    path = d / "inventory.yml"
    write_atomic(path, yaml.safe_dump(inv, sort_keys=False))
    return path


def _summary(data: dict, alloc: Allocation | None = None) -> str:
    head = f"{data['deployment']} is up on {data['provider']}"
    lines = [head + (f" (jump host {data['jump_host']})" if data["jump_host"] else "")]
    if data.get("measurement"):
        host = data.get("measurement_host")
        lines.append("  measurement: held still" + (f" on {host}" if host else ""))
    for name, comp in data["components"].items():
        ports = ", ".join(f"{k} {v}" for k, v in comp["ports"].items())
        for h in comp["hosts"]:
            # The gateway is reached on its outside address, not on mgmt. A container
            # has neither: its URLs say where it answers.
            addr = h.get("outside") or h.get("mgmt") or ""
            lines.append(f"  {name:<12} {h['name']:<28} {addr:<16} {ports}")
        for url in comp.get("urls", {}).values():
            lines.append(f"    {url}")
    for n in alloc.nodes if alloc else []:
        if n.numa is not None:
            lines.append(f"  {n.hostname:<28} numa node {n.numa.host_node}  cpus {n.numa.cpus}")
    return "\n".join(lines)


# The gateway's outside address, kept for `olab down`; DHCP may hand out a different one each time.
OUTSIDE_FILE = "outside"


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


def _recorded_outside(d: Path) -> IPv4Address | None:
    """The gateway's outside address `up` recorded, or None without one."""
    try:
        return IPv4Address((d / OUTSIDE_FILE).read_text().strip())
    except (OSError, ValueError):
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
    # The project file, not the allocation, marks a compose lab: an unreadable allocation
    # must not leave its containers, volumes and ports running.
    if compose.has_project(d):
        try:
            compose.destroy(runner, d, cfg.base_env() if cfg else None)
        except RunError as e:
            raise PartialError(
                f"{e}; deployment {name} is kept, fix the cause and re-run `olab down {name}`"
            ) from None
    elif has_state:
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
        _forget_host_keys(runner, alloc, cfg.base_env(), _recorded_outside(d))
    # Remove the directory first: a failed rmtree must not leave a freed allocation behind.
    shutil.rmtree(d)
    if alloc is not None:
        release(name, state_root())
    print(f"{name} is down")
    return 0


def cmd_show(args, runner: Runner) -> int:
    if args.name:
        d = _existing_dir(args.name)
        print(_summary(_load_endpoints(d, args.name), _read_alloc(d)))
        return 0
    base = state_root() / "deployments"
    for d in sorted(p for p in base.iterdir() if p.is_dir()) if base.is_dir() else []:
        alloc = _read_alloc(d)
        if alloc is None:
            print(f"{d.name} (unreadable)")
            continue
        # A container has no mgmt address, so show where it sits on its first network.
        addrs = ", ".join(str(n.mgmt or next(iter(n.internal.values()))) for n in alloc.nodes)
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


def _gate_or_raise(spec: Spec, cfg: Config, pcfg: ProviderConfig, runner: Runner) -> None:
    """Run the provider gate for the lab and raise the first fail as a ConfigError."""
    gated = gate(
        cfg,
        pcfg,
        runner,
        known_hosts(),
        cfg.base_env(),
        measurement=spec.measurement,
        lab_memory_mib=spec.memory_mib(),
        cpu_probe_image=compose.cpu_probe_image(spec),
    )
    if bad := failed(gated):
        raise ConfigError(f"check failed: {bad[0].message}", bad[0].key)


def cmd_up(args, runner: Runner) -> int:
    spec = load_spec(Path(args.file))
    for i, pb in enumerate(spec.post_deploy):
        if not pb.is_file():
            raise SpecError(f"post_deploy[{i}]", f"playbook {pb} not found")
    cfg = load_config()
    pcfg = _provider(cfg, args.provider)
    if pcfg.name == "compose":
        return _up_compose(runner, spec, cfg, pcfg)
    tofu_env = _tofu_env(cfg, pcfg)
    if gateway_component(spec) and pcfg.outside is None:
        raise ConfigError(
            "the spec has a gateway component but the provider has no outside network",
            f"providers.{pcfg.name}.outside",
        )
    _check_outside_address(spec, pcfg)
    _check_jump_host(spec, pcfg)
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
    _gate_or_raise(spec, cfg, pcfg, runner)
    try:
        public_key = cfg.ssh_public_key.read_text()
    except OSError as e:
        raise ConfigError(
            f"cannot read {cfg.ssh_public_key}: {e.strerror or 'I/O error'}", "ssh_public_key"
        ) from None
    tofu_root(pcfg.name)
    site = _site_playbook()
    pool_dir = _kvm_pool_path(runner, pcfg, cfg) if pcfg.name == "kvm" else None

    alloc = allocate(spec, pcfg, state_root())
    d = deployment_dir(spec.name)
    ensure_secrets(d, KEYS + MONITORING_KEYS if monitoring_component(spec) else KEYS)
    try:
        _deploy(runner, spec, cfg, pcfg, alloc, d, public_key, tofu_env, site, pool_dir)
    except (RunError, SshWaitError, OutsideAddressError) as e:
        # A measurement lab refuses a second `olab up`, so do not offer it as the cure.
        cure = (
            f"run `olab down {spec.name}`"
            if spec.measurement
            else f"re-run `olab up` or run `olab down {spec.name}`"
        )
        raise PartialError(f"{e}; deployment {spec.name} is partially created; {cure}") from None
    return 0


def _up_compose(runner: Runner, spec: Spec, cfg: Config, pcfg: ProviderConfig) -> int:
    """Bring the lab up as a Compose project. No tofu, SSH, inventory or Ansible."""
    compose.check_spec(spec)
    # A lab that cannot run or fit must allocate nothing.
    _gate_or_raise(spec, cfg, pcfg, runner)
    env = cfg.base_env()
    alloc = allocate_compose(spec, pcfg, state_root(), engine_subnets(runner, env))
    d = deployment_dir(spec.name)
    try:
        endpoints = compose.deploy(runner, spec, alloc, d, env)
    except RunError as e:
        raise PartialError(
            f"{e}; deployment {spec.name} is partially created; "
            f"re-run `olab up` or run `olab down {spec.name}`"
        ) from None
    write_endpoints(endpoints, d)
    print(_summary(endpoints, alloc))
    return 0


_STATUS = {"pass": "ok", "warn": "warn", "fail": "FAIL"}


def cmd_check(args, runner: Runner) -> int:
    cfg = load_config()
    pcfg = _provider(cfg, args.provider)
    token = None
    if pcfg.name in ("proxmox", "vmware"):
        try:
            token = pcfg.secret()
        except ConfigError:
            # The gate prints the fail line that names the variable.
            pass
    env = cfg.base_env()
    # Without a spec there is no lab to ask about, which is what `olab check` always did.
    spec = load_spec(Path(args.file)) if args.file else None
    if spec and pcfg.name == "compose":
        # As `olab up` does: a spec the compose provider cannot run is refused
        # before the engine is asked.
        compose.check_spec(spec)
    results = gate(
        cfg,
        pcfg,
        runner,
        known_hosts(),
        env,
        measurement=spec.measurement if spec else False,
        lab_memory_mib=spec.memory_mib() if spec else 0,
        cpu_probe_image=compose.cpu_probe_image(spec) if spec else "",
    )
    raw = yaml.safe_load(
        Path(os.environ.get("OLAB_CONFIG") or DEFAULT_CONFIG).expanduser().read_text()
    )
    # The steps read the provider from the config; check the one asked for.
    raw = {**raw, "default_provider": pcfg.name}
    login = (VSPHERE_USER, VSPHERE_PASSWORD_ENV)
    if pcfg.name == "vmware" and any(r.key in login for r in failed(results)):
        # A second login with a rejected password brings the vCenter SSO lockout closer.
        steps: tuple[str, ...] = ()
    elif pcfg.name in ("kvm", "vmware"):
        steps = ("networks",)
    else:
        steps = ("networks", "vm_ids") if token else ()
    for step in steps:
        results += [
            r
            for r in check_step(step, raw, token, runner, known_hosts(), env)
            if r.status == "warn"
        ]
    for r in results:
        print(f"{_STATUS[r.status]:<5} {r.key}  {r.message}")
    return 1 if failed(results) else 0


def _check_jump_host(spec: Spec, pcfg: ProviderConfig) -> None:
    """Refuse a spec that needs the provider jump host when the vSphere config has none.

    A lab without a gateway sits on the routed mgmt network, and external hosts are
    reached through the provider jump host, so both need one.
    """
    if pcfg.jump_host is not None:
        return
    where = f"providers.{pcfg.name}.jump_host"
    if gateway_component(spec) is None:
        raise ConfigError(
            "jump_host is not set, "
            "so only a spec with a gateway component can run on this provider",
            where,
        )
    if spec.external:
        raise ConfigError("jump_host is not set, and olab reaches external hosts through it", where)


def _check_outside_address(spec: Spec, pcfg: ProviderConfig) -> None:
    """Refuse a fixed outside address in the internal block or in the mgmt address range.

    The outside network may be the provider's mgmt network, so its cidr is allowed.
    Inside that cidr the network and broadcast addresses, the mgmt gateway and the
    mgmt DNS servers are refused.
    """
    gw = gateway_component(spec)
    if gw is None or gw.outside is None or gw.outside.dhcp:
        return
    iface = gw.outside.interface
    where = f"components.{gw.name}.outside.address"
    if iface.network.overlaps(pcfg.internal_cidr):
        raise ConfigError(f"{iface} overlaps the internal network {pcfg.internal_cidr}", where)
    mgmt = pcfg.mgmt
    if mgmt.range_start <= iface.ip <= mgmt.range_end:
        raise ConfigError(
            f"{iface.ip} is in the mgmt address range {mgmt.range_start}-{mgmt.range_end}",
            where,
        )
    if iface.ip in mgmt.cidr:
        taken = {
            mgmt.cidr.network_address: "the network address",
            mgmt.cidr.broadcast_address: "the broadcast address",
            **{d: "a mgmt DNS server" for d in mgmt.dns},
            mgmt.gateway: "the mgmt gateway",
        }
        if iface.ip in taken:
            raise ConfigError(f"{iface.ip} is {taken[iface.ip]} of {mgmt.cidr}", where)


def _kvm_pool_path(runner: Runner, pcfg: ProviderConfig, cfg: Config) -> str:
    return kvm_pool_path(runner, pcfg, cfg, known_hosts(), cfg.base_env())


def _apply_gateway(
    runner: Runner,
    apply: list[str],
    pcfg: ProviderConfig,
    gw: Component,
    node_key: str,
    tofu_dir: Path,
    tofu_env: dict[str, str],
) -> None:
    """Apply the gateway VM `node_key` alone, with the `apply` command.

    Raises OutsideAddressError, naming the cure, when a vSphere gateway got no DHCP lease
    on its outside port group, and RunError for any other failure.
    """
    address = _vm_resource(pcfg.name, node_key)
    try:
        runner.run([*apply, f"-target={address}"], env=tofu_env)
    except RunError as e:
        if pcfg.name != "vmware" or gw.outside is None or not gw.outside.dhcp:
            raise
        # The vSphere provider records the VM in state before it waits for the guest
        # network, and the root sets no tags, custom attributes or customization. So a
        # gateway VM that this apply left tainted failed in the wait for its lease. A VM
        # from an earlier `olab up` that this apply never reached is not tainted.
        try:
            shown = json.loads(
                runner.run(
                    ["tofu", f"-chdir={tofu_dir}", "show", "-json"],
                    env=tofu_env,
                    quiet=True,
                    capture=True,
                )
                or "{}"
            )
        except (RunError, ValueError):
            raise e from None
        resources = shown.get("values", {}).get("root_module", {}).get("resources", [])
        if not any(r.get("address") == address and r.get("tainted") for r in resources):
            raise
        # cmd_up refuses a gateway spec on a provider without an outside network.
        raise OutsideAddressError(
            f"the gateway {gw.name} got no DHCP lease on {pcfg.outside.portgroup} within "
            f"{DHCP_WAIT_MINUTES} minutes; set a fixed components.{gw.name}.outside.address "
            "with gateway and dns"
        ) from None


def _deploy(runner, spec, cfg, pcfg, alloc, d, public_key, tofu_env, site, pool_dir=None) -> None:
    tofu_dir = d / "tofu"
    sync_tofu_root(pcfg.name, tofu_dir)
    tfvars = render_vars(
        spec, alloc, pcfg, public_key, ssh_private_key=cfg.ssh_private_key, pool_dir=pool_dir
    )
    write_atomic(tofu_dir / TFVARS, json.dumps(tfvars, indent=2) + "\n")

    chdir = f"-chdir={tofu_dir}"
    apply = ["tofu", chdir, "apply", "-auto-approve", "-input=false"]
    plain_env = cfg.base_env()
    runner.run(["tofu", chdir, "init", "-input=false"], env=tofu_env)
    gw = gateway_component(spec)
    outside_ip = None
    if gw is None:
        _forget_host_keys(runner, alloc, plain_env)
    else:
        # The lab VMs boot with the gateway as their router and resolver, so it goes first.
        node = next(n for n in alloc.nodes if n.component == gw.name)
        _apply_gateway(runner, apply, pcfg, gw, node.key, tofu_dir, tofu_env)
        outside_ip = outside_address(runner, cfg, pcfg, spec, alloc, tofu_dir, tofu_env)
        # Recorded before the first ssh adds its key, so `olab down` can forget it even
        # when this `up` fails before it writes the endpoints (#187).
        if outside_ip is not None:
            write_atomic(d / OUTSIDE_FILE, f"{outside_ip}\n")
        _forget_host_keys(runner, alloc, plain_env, outside_ip)
        _wait_for_gateway(runner, node.hostname, outside_ip, cfg.ssh_private_key, plain_env)
    runner.run(apply, env=tofu_env)
    _pin_numa(runner, alloc, pcfg, cfg)

    inventory = _write_inventory(spec, alloc, pcfg, cfg, d, outside_ip)
    endpoints = build_endpoints(spec, alloc, pcfg, outside_ip)
    write_endpoints(endpoints, d)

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

    print(_summary(endpoints, alloc))


def _pin_numa(runner: Runner, alloc: Allocation, pcfg: ProviderConfig, cfg: Config) -> None:
    """Pin each placed Proxmox VM's threads to its node's CPUs, from the host.

    Proxmox VE accepts the affinity option only from root@pam with a password, never from an
    API token, so olab runs the same taskset Proxmox would run, over the jump host it already
    has. The guest memory is bound by the numa block in the tofu root. A VM stopped and
    started from the Proxmox side loses the pinning until the next `olab up`.
    """
    if pcfg.name != "proxmox":
        return
    host, port = split_port(pcfg.jump_host)
    argv = ["ssh", *ssh_direct_args(cfg.ssh_private_key, known_hosts())]
    if port:
        argv += ["-p", port]
    env = cfg.base_env()
    for node in alloc.nodes:
        if node.numa is None or node.vm_id is None:
            continue
        pid = f'"$(cat /var/run/qemu-server/{node.vm_id}.pid)"'
        command = f"taskset --cpu-list --all-tasks --pid {node.numa.cpus} {pid}"
        runner.run([*argv, host, command], env=env, quiet=True)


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
        # olab + 7 hex digits, like the internal bridges in providers/kvm/main.tf (#199).
        "olab_mgmt_bridge_name": (
            # SHA-1 only derives a name and must match the HCL sha1(). It secures nothing.
            # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1
            "olab" + hashlib.sha1(mgmt.network.encode(), usedforsecurity=False).hexdigest()[:7]
            if mgmt.network is not None
            else None
        ),
        "olab_mgmt_gateway": str(mgmt.gateway),
        "olab_mgmt_prefix": mgmt.cidr.prefixlen,
    }


def cmd_prepare(args, runner: Runner) -> int:
    cfg = load_config()
    pcfg = _provider(cfg, args.provider)
    if pcfg.name == "compose":
        print("The compose provider needs no preparation")
        return 0
    playbook = olab_home() / "ansible" / f"prepare-{pcfg.name}.yml"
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
        common = ssh_direct_args(cfg.ssh_private_key, known_hosts())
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


def _needs_setup() -> bool:
    """Whether olab web should open the setup page: no usable config, or no deployment yet."""
    try:
        load_config()
    except ConfigError:
        return True
    return not list_deployments(state_root())


def cmd_web(args, runner: Runner) -> int:
    if args.name:
        _existing_dir(args.name)
        page = f"/#{args.name}"
    else:
        page = "/setup" if _needs_setup() else "/"
    server = WebServer(args.bind, args.port, state_root(), runner=runner)
    print(f"olab web: http://127.0.0.1:{server.server_address[1]}{page}", flush=True)
    # olab is PID 1 in the container, where SIGTERM has no default action.
    signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        # Ctrl-C is how a user stops olab web; it is not an error, and finally closes the socket.
        pass
    finally:
        server.server_close()
    return 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="olab", description=olab_doc)
    p.add_argument("--version", action="version", version=f"olab {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="check a spec file")
    v.add_argument("-f", "--file", required=True, help="spec file")
    v.set_defaults(func=cmd_validate)

    u = sub.add_parser("up", help="create or update a deployment")
    u.add_argument("-f", "--file", required=True, help="spec file")
    u.add_argument("--provider", help="provider from the config (default: default_provider)")
    u.set_defaults(func=cmd_up)

    c = sub.add_parser("check", help="check the provider config against the host")
    c.add_argument("--provider", help="provider from the config (default: default_provider)")
    c.add_argument("-f", "--file", help="spec file; runs the checks that lab needs too")
    c.set_defaults(func=cmd_check)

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

    w = sub.add_parser(
        "web", help="serve the setup wizard, a page that draws a deployment, and the stack editor"
    )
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
