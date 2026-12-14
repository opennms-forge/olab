# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Checks of a Proxmox, KVM or vSphere host against the config the wizard holds.

Each step returns CheckResults keyed by the config path it covers. The token is
passed to the API client only; it never appears in a result.
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from ipaddress import IPv4Interface
from pathlib import Path
from typing import Any, Literal

from olab import libvirt_host, proxmox, vsphere_host
from olab.allocate import AllocationError, _addresses, used
from olab.config import (
    Config,
    ConfigError,
    MgmtNet,
    OutsideNet,
    ProviderConfig,
    _int_range,
    _internal_cidr,
    _key_path,
    _mgmt,
    _outside,
)
from olab.engine import engine_gate
from olab.image import BASE_IMAGE
from olab.libvirt_host import command, jump_argv, remote, virsh
from olab.proxmox import ApiError
from olab.run import RunError, Runner
from olab.sshargs import split_port, ssh_direct_args
from olab.state import state_root
from olab.vsphere_host import CERTIFICATE_NOT_TRUSTED, VsphereError

STEPS: tuple[str, ...] = ("host", "token", "ssh", "node", "networks", "vm_ids", "save")
STEPS_PROXMOX = STEPS
STEPS_KVM: tuple[str, ...] = ("host", "ssh", "pool", "networks", "image", "save")
STEPS_VMWARE: tuple[str, ...] = (
    "host",
    "secret",
    "ssh",
    "placement",
    "networks",
    "template",
    "save",
)
_STEPS_BY_PROVIDER = {"proxmox": STEPS_PROXMOX, "kvm": STEPS_KVM, "vmware": STEPS_VMWARE}


def key(provider: str, suffix: str) -> str:
    """Return the config path of `suffix` under the provider's section."""
    return f"providers.{provider}.{suffix}"


def steps_for(provider: str) -> tuple[str, ...]:
    """Return the wizard steps of a provider, or () when the wizard does not know it."""
    return _STEPS_BY_PROVIDER.get(provider, ())


def provider_of(raw: Any) -> str | None:
    """Return the provider the wizard configures: the default one, else the only one."""
    if not isinstance(raw, dict):
        return None
    providers = raw.get("providers")
    if not isinstance(providers, dict):
        return None
    default = raw.get("default_provider")
    if isinstance(default, str) and isinstance(providers.get(default), dict):
        return default
    if len(providers) == 1:
        return next(iter(providers))
    return None


# What the bpg/proxmox provider needs to clone and configure VMs, allocate disks,
# upload snippets and read the host. Confirmed against the PVE 9.2 role definitions.
# The guest-agent reads that tell the provider each VM's addresses need one of
# GUEST_AGENT_PRIVILEGES on top: VM.GuestAgent.Audit on PVE 9, VM.Monitor on PVE 8.
REQUIRED_PRIVILEGES: frozenset[str] = frozenset(
    {
        "VM.Allocate",
        "VM.Clone",
        "VM.Config.CDROM",
        "VM.Config.CPU",
        "VM.Config.Cloudinit",
        "VM.Config.Disk",
        "VM.Config.HWType",
        "VM.Config.Memory",
        "VM.Config.Network",
        "VM.Config.Options",
        "VM.Audit",
        "VM.PowerMgmt",
        "Datastore.Allocate",
        "Datastore.AllocateSpace",
        "Datastore.AllocateTemplate",
        "Datastore.Audit",
        "SDN.Use",
        "Sys.Audit",
    }
)

# PVE 9 removed VM.Monitor and moved the guest-agent reads to VM.GuestAgent.*.
GUEST_AGENT_PRIVILEGES: frozenset[str] = frozenset({"VM.GuestAgent.Audit", "VM.Monitor"})

ENDPOINT = key("proxmox", "endpoint")
INSECURE = key("proxmox", "insecure")
TOKEN_ENV = key("proxmox", "api_token_env")
JUMP_HOST = key("proxmox", "jump_host")
PRIVATE_KEY = "ssh_private_key"
PUBLIC_KEY = "ssh_public_key"
NODE = key("proxmox", "node")
STORAGE = key("proxmox", "storage")
SNIPPETS = key("proxmox", "snippets_datastore")
MGMT = key("proxmox", "mgmt")
MGMT_BRIDGE = key("proxmox", "mgmt.bridge")
INTERNAL = key("proxmox", "internal")
INTERNAL_BRIDGE = key("proxmox", "internal.bridge")
OUTSIDE_BRIDGE = key("proxmox", "outside.bridge")
TEMPLATE = key("proxmox", "template_vm_id")
VM_ID_RANGE = key("proxmox", "vm_id_range")
KVM_JUMP_HOST = key("kvm", "jump_host")
KVM_URI = key("kvm", "uri")
KVM_POOL = key("kvm", "storage_pool")
VSPHERE_SERVER = key("vmware", "server")
VSPHERE_INSECURE = key("vmware", "insecure")
VSPHERE_USER = key("vmware", "user")
VSPHERE_PASSWORD_ENV = key("vmware", "password_env")
VSPHERE_JUMP_HOST = key("vmware", "jump_host")
NO_JUMP_HOST = "no jump host: only labs with a gateway can run on this provider"
NO_JUMP_PING = "no jump host: mgmt ping skipped, only labs with a gateway can run on this provider"
# The config loader rejects an empty jump_host, so the wizard steps do too.
EMPTY_JUMP_HOST = "jump_host is empty, remove it from the config to run without a jump host"
VSPHERE_DATACENTER = key("vmware", "datacenter")
VSPHERE_CLUSTER = key("vmware", "cluster")
VSPHERE_DATASTORE = key("vmware", "datastore")
VSPHERE_FOLDER = key("vmware", "folder")
VSPHERE_HOST = key("vmware", "host")
VSPHERE_MEASUREMENT = key("vmware", "measurement")
VSPHERE_TEMPLATE = key("vmware", "template")
VSPHERE_SWITCH = key("vmware", "internal.switch")
VSPHERE_MGMT_PORTGROUP = key("vmware", "mgmt.portgroup")
VSPHERE_OUTSIDE_PORTGROUP = key("vmware", "outside.portgroup")
# The variable olab reads the vCenter password from when the config names none.
DEFAULT_PASSWORD_ENV = "VSPHERE_PASSWORD"
# Steps only the vSphere wizard has.
_VMWARE_ONLY = ("secret", "placement", "template")

# The most mgmt addresses the networks step pings in one sweep.
SWEEP_CAP = 256

# What an API call or an answer of an unexpected shape raises while a check reads it.
_ODD_ANSWER = (ApiError, TypeError, AttributeError, KeyError, ValueError)


@dataclass(frozen=True)
class CheckResult:
    key: str
    status: Literal["pass", "warn", "fail"]
    message: str


def failed(results: list[CheckResult]) -> list[CheckResult]:
    return [r for r in results if r.status == "fail"]


def check_step(
    step: str,
    raw: dict,
    token: str | None,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None = None,
    provider: str | None = None,
) -> list[CheckResult]:
    """Run one wizard step's checks against the host `raw` describes.

    `env` is the environment of each ssh run; pass one without the token variable.
    `provider` is the one the wizard edits, by default the one `raw` names.
    For vSphere, `token` carries the vCenter password.
    """
    if (provider or provider_of(raw)) == "vmware" or step in _VMWARE_ONLY:
        return _vmware_step(step, raw, token, runner, known_hosts, env)
    if (provider or provider_of(raw)) == "kvm" or step == "pool":
        return _kvm_step(step, raw, runner, known_hosts, env)
    if step == "host":
        return _host(raw)
    if step == "token":
        return _token(raw, token)
    if step == "ssh":
        return _ssh(raw, runner, known_hosts, env)
    if step == "node":
        return _node(raw, token, runner, known_hosts, env)
    if step == "networks":
        return _networks(raw, "proxmox", token, runner, known_hosts, env)
    if step == "vm_ids":
        return _vm_ids(raw, token)
    return []


def choices(
    step: str,
    raw: dict,
    token: str | None,
    runner: Runner | None = None,
    known_hosts: Path | None = None,
    env: dict[str, str] | None = None,
    provider: str | None = None,
) -> dict[str, Any]:
    """Return what the wizard page fills its dropdowns and prefills from for `step`.

    A KVM step reads the host over ssh, so it needs `runner` and `known_hosts`.
    `provider` is the one the wizard edits, by default the one `raw` names.
    """
    if (provider or provider_of(raw)) == "vmware":
        return _vsphere_choices(step, raw, token)
    kvm_networks = step == "networks" and (provider or provider_of(raw)) == "kvm"
    if step == "pool" or kvm_networks:
        if runner is None or known_hosts is None:
            return {}
        if kvm_networks:
            return _kvm_network_choices(raw, runner, known_hosts, env)
        return _pool_choices(raw, runner, known_hosts, env)
    if step not in ("node", "networks") or _missing(raw, (ENDPOINT,)):
        return {}
    api = _api(raw, token)
    try:
        if step == "node":
            nodes = [n.get("node") for n in api.get("nodes")]
            node = _value(raw, NODE) or (nodes[0] if nodes else None)
            storages = api.get(f"nodes/{node}/storage") if node else []
            return {
                "nodes": nodes,
                "storages": [
                    {
                        "name": s.get("storage"),
                        "content": _content(s),
                        "avail_gib": int(s.get("avail") or 0) // 1024**3,
                    }
                    for s in storages
                ],
            }
        if _missing(raw, (NODE,)):
            return {}
        bridges = _bridges(api, _value(raw, NODE))
        suggested: dict[str, Any] = {}
        if first := _management_interface(bridges.values()):
            gateway = first.get("gateway")
            suggested = {
                "cidr": str(IPv4Interface(first["cidr"]).network),
                "gateway": gateway,
                "dns": [gateway] if gateway else [],
            }
        return {
            "bridges": [
                {
                    "name": name,
                    "vlan_aware": bool(b.get("bridge_vlan_aware")),
                    "cidr": b.get("cidr"),
                    "gateway": b.get("gateway"),
                }
                for name, b in bridges.items()
            ],
            "suggested": suggested,
        }
    except _ODD_ANSWER:
        return {}


def find_template(raw: dict, token: str | None, provider: str | None = None) -> dict[str, Any]:
    """Look for the template VM on the node `raw` names, for the wizard to prefill.

    For vSphere, `token` carries the vCenter password and the answer names the template.
    """
    if (provider or provider_of(raw)) == "vmware":
        found = _vsphere_template(raw, token)[0]
        if found.message == "missing":
            return {"template": None, "message": f"{found.key} is missing"}
        name = _template_name(raw) if found.status == "pass" else None
        return {"template": name, "message": found.message}
    if missing := _missing(raw, (ENDPOINT, NODE)):
        return {"template_vm_id": None, "message": f"{missing[0].key} is missing"}
    node = _value(raw, NODE)
    try:
        found = _api(raw, token).get("cluster/resources", {"type": "vm"})
        ids = [
            r.get("vmid")
            for r in found
            if isinstance(r, dict) and r.get("node") == node and r.get("template") == 1
        ]
    except _ODD_ANSWER as exc:
        return {"template_vm_id": None, "message": str(exc)}
    if len(ids) == 1:
        return {"template_vm_id": ids[0], "message": f"template VM {ids[0]}"}
    if not ids:
        return {"template_vm_id": None, "message": f"no template VM on {node}, run olab prepare"}
    listed = ", ".join(str(i) for i in ids)
    message = f"several templates on {node}: {listed}, set template_vm_id by hand"
    return {"template_vm_id": None, "message": message}


def find_image(
    raw: dict, runner: Runner, known_hosts: Path, env: dict[str, str] | None = None
) -> dict[str, Any]:
    """Look for the base image volume in the KVM storage pool `raw` names."""
    found = _image_step(raw, runner, known_hosts, env)
    return {"present": found.status == "pass", "message": found.message}


def _image_step(
    raw: dict, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> CheckResult:
    """The wizard's image check: a missing image warns, as olab prepare runs after Save."""
    if missing := _missing(raw, (PRIVATE_KEY, KVM_JUMP_HOST, KVM_POOL)):
        return CheckResult(KVM_POOL, "fail", f"{missing[0].key} is missing")
    jump_host = _value(raw, KVM_JUMP_HOST)
    if bad := _option_host(jump_host, KVM_JUMP_HOST):
        return CheckResult(KVM_POOL, "fail", bad[0].message)
    run = _kvm_remote(raw, runner, known_hosts, env)
    return _kvm_image(run, str(_value(raw, KVM_POOL)), jump_host, _kvm_uri(raw), gate=False)


def gate(
    cfg: Config,
    pcfg: ProviderConfig,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None = None,
    *,
    measurement: bool = False,
    lab_memory_mib: int = 0,
    cpu_probe_image: str = "",
) -> list[CheckResult]:
    """Run the deterministic checks `olab up` needs to pass on a Proxmox, KVM or vSphere host.

    Pings and the VM id listing are left out: they only warn. `env` is the
    environment of each ssh run; pass one without the token variable.
    `measurement` is the lab's own `measurement:`; it adds the checks that lab needs.
    `lab_memory_mib` is what its VMs add up to, which a measurement lab reserves.
    `cpu_probe_image` is the image a compose engine must be able to start; the other
    providers ignore it.
    """
    if pcfg.name == "compose":
        return engine_gate(runner, env, lab_memory_mib, cpu_probe_image)
    if pcfg.name == "kvm":
        return _kvm_gate(cfg, pcfg, runner, known_hosts, env, measurement)
    if pcfg.name == "vmware":
        return _vsphere_gate(cfg, pcfg, runner, known_hosts, env, measurement, lab_memory_mib)
    if pcfg.name != "proxmox":
        return []
    results = _host_answers(_connect(pcfg.endpoint, None, pcfg.insecure), pcfg.endpoint)
    if failed(results):
        return results
    try:
        token = pcfg.secret()
    except ConfigError as exc:
        return [*results, CheckResult(TOKEN_ENV, "fail", exc.message)]
    api = _connect(pcfg.endpoint, token, pcfg.insecure)
    results += _token_privileges(api, pcfg.endpoint)
    if failed(results):
        return results
    results += _ssh_jump(cfg.ssh_private_key, pcfg.jump_host, runner, known_hosts, env)
    results += _node_storage(api, pcfg.node, pcfg.storage, pcfg.snippets_datastore)
    if failed(results):
        return results
    results += _ssh_node(
        api, pcfg.node, cfg.ssh_private_key, pcfg.jump_host, runner, known_hosts, env
    )
    wanted = [(MGMT_BRIDGE, pcfg.mgmt.bridge, False), (INTERNAL_BRIDGE, pcfg.internal_bridge, True)]
    if pcfg.outside is not None and pcfg.outside.bridge:
        wanted.append((OUTSIDE_BRIDGE, pcfg.outside.bridge, False))
    results += _bridge_checks(api, pcfg.node, wanted)
    results += _template(api, pcfg.node, pcfg.template_vm_id)
    if measurement:
        results.append(_measurement_numa(pcfg))
    return results


def _value(raw: dict, key: str) -> Any:
    """Return the value at dotted `key`, or None when any part is missing."""
    node: Any = raw
    for part in key.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _missing(raw: dict, keys: tuple[str, ...]) -> list[CheckResult]:
    return [CheckResult(k, "fail", "missing") for k in keys if _value(raw, k) in (None, "")]


def _connect(endpoint: str | None, token: str | None, insecure: bool) -> proxmox.ProxmoxApi:
    return proxmox.api_factory(endpoint, token, insecure)


def _api(raw: dict, token: str | None) -> proxmox.ProxmoxApi:
    return _connect(_value(raw, ENDPOINT), token, bool(_value(raw, INSECURE)))


def _host(raw: dict) -> list[CheckResult]:
    if missing := _missing(raw, (ENDPOINT,)):
        return missing
    return _host_answers(_api(raw, None), _value(raw, ENDPOINT))


def _host_answers(api: proxmox.ProxmoxApi, endpoint: str | None) -> list[CheckResult]:
    """Prove the API answers on the endpoint; access/domains is the one call without a token."""
    try:
        realms = api.get("access/domains")
    except ApiError as exc:
        key = INSECURE if exc.status == 0 and "certificate" in exc.message else ENDPOINT
        return [CheckResult(key, "fail", exc.message)]
    if not isinstance(realms, list):
        hint = f"{endpoint} answered without a realm list, is it the Proxmox API on port 8006?"
        return [CheckResult(ENDPOINT, "fail", hint)]
    return [CheckResult(ENDPOINT, "pass", "Proxmox API answers")]


def _token(raw: dict, token: str | None) -> list[CheckResult]:
    if missing := _missing(raw, (ENDPOINT, TOKEN_ENV)):
        return missing
    if token is None:
        env = _value(raw, TOKEN_ENV)
        hint = f"paste the token, or export {env} before starting olab web"
        return [CheckResult(TOKEN_ENV, "fail", hint)]
    return _token_privileges(_api(raw, token), _value(raw, ENDPOINT))


def _token_privileges(api: proxmox.ProxmoxApi, endpoint: str | None) -> list[CheckResult]:
    try:
        permissions = api.get("access/permissions")
    except ApiError as exc:
        if exc.status == 401:
            return [
                CheckResult(TOKEN_ENV, "fail", "token rejected, check user, token id and secret")
            ]
        return [CheckResult(TOKEN_ENV, "fail", exc.message)]
    root = permissions.get("/") if isinstance(permissions, dict) else None
    if not root:
        hint = "the token has no privileges, create it with privilege separation off"
        return [CheckResult(TOKEN_ENV, "fail", hint)]
    held = {p for p, v in root.items() if v}
    lacking = sorted(REQUIRED_PRIVILEGES - held)
    if not GUEST_AGENT_PRIVILEGES & held:
        lacking.append("VM.GuestAgent.Audit (or VM.Monitor on Proxmox VE 8)")
    if lacking:
        return [CheckResult(TOKEN_ENV, "fail", f"token lacks {', '.join(lacking)}")]
    try:
        version = api.get("version")
    except ApiError as exc:
        return [CheckResult(TOKEN_ENV, "fail", exc.message)]
    if not isinstance(version, dict) or not version.get("version"):
        hint = f"{endpoint} answered without a version, is it the Proxmox API on port 8006?"
        return [CheckResult(ENDPOINT, "fail", hint)]
    message = f"token may manage VMs on Proxmox VE {version['version']}"
    return [CheckResult(TOKEN_ENV, "pass", message)]


def _ssh(
    raw: dict, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> list[CheckResult]:
    if missing := _missing(raw, (PRIVATE_KEY, JUMP_HOST)):
        return missing
    return _ssh_jump(
        _key_path(_value(raw, PRIVATE_KEY)), _value(raw, JUMP_HOST), runner, known_hosts, env
    )


def _option_host(value: str, where: str = JUMP_HOST) -> list[CheckResult]:
    """Fail a host value ssh would read as an option, or return no result."""
    if str(value).startswith("-"):
        return [CheckResult(where, "fail", f"{value} is not a host name")]
    return []


_jump_argv = jump_argv


def _private_key(key: Path) -> list[CheckResult]:
    if not key.is_file():
        hint = f"{key} not found, run ssh-keygen -t ed25519 -f {key}"
        return [CheckResult(PRIVATE_KEY, "fail", hint)]
    return [CheckResult(PRIVATE_KEY, "pass", f"{key} found")]


def _no_jump_host_keys(raw: dict, key: Path) -> list[CheckResult]:
    """Without a jump host olab still logs into the gateway with this key pair."""
    if failed(results := _private_key(key)):
        return results
    pub = _key_path(_value(raw, PUBLIC_KEY)) if _value(raw, PUBLIC_KEY) else Path(f"{key}.pub")
    if pub.is_file():
        results.append(CheckResult(PUBLIC_KEY, "pass", f"{pub} found"))
    else:
        results.append(CheckResult(PUBLIC_KEY, "fail", f"{pub} not found"))
    return [*results, CheckResult(VSPHERE_JUMP_HOST, "warn", NO_JUMP_HOST)]


def _ssh_jump(
    key: Path,
    jump_host: str,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None,
    where: str = JUMP_HOST,
) -> list[CheckResult]:
    if bad := _option_host(jump_host, where):
        return bad
    if failed(found := _private_key(key)):
        return found
    host, port = split_port(jump_host)
    try:
        runner.run([*_jump_argv(key, jump_host, known_hosts), "true"], env=env, quiet=True)
    except RunError:
        copy_id = f"ssh-copy-id -i {key}.pub {f'-p {port} ' if port else ''}{host}"
        return [CheckResult(where, "fail", f"ssh as {host} failed, run {copy_id}")]
    return [CheckResult(where, "pass", f"ssh as {host} works")]


def _content(storage: dict) -> list[str]:
    return [c for c in str(storage.get("content", "")).split(",") if c]


def _node(
    raw: dict, token: str | None, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> list[CheckResult]:
    if missing := _missing(raw, (ENDPOINT, NODE, STORAGE, SNIPPETS, PRIVATE_KEY, JUMP_HOST)):
        return missing
    api = _api(raw, token)
    node = _value(raw, NODE)
    results = _node_storage(api, node, _value(raw, STORAGE), _value(raw, SNIPPETS))
    if failed(results):
        return results
    key = _key_path(_value(raw, PRIVATE_KEY))
    jump_host = _value(raw, JUMP_HOST)
    return results + _ssh_node(api, node, key, jump_host, runner, known_hosts, env)


def _node_storage(
    api: proxmox.ProxmoxApi, node: str | None, storage: str | None, snippets: str | None
) -> list[CheckResult]:
    try:
        return _node_storage_answers(api, node, storage, snippets)
    except _ODD_ANSWER as exc:
        return [_unexpected(NODE, exc)]


def _unexpected(key: str, exc: Exception) -> CheckResult:
    """Turn an API error, or an answer of an unexpected shape, into a fail on `key`."""
    if isinstance(exc, ApiError):
        return CheckResult(key, "fail", exc.message)
    return CheckResult(key, "fail", "the Proxmox API answered in an unexpected shape")


def _node_storage_answers(
    api: proxmox.ProxmoxApi, node: str | None, storage: str | None, snippets: str | None
) -> list[CheckResult]:
    nodes = [n.get("node") for n in api.get("nodes")]
    if node not in nodes:
        hint = f"node {node} not found, the host has {', '.join(map(str, nodes))}"
        return [CheckResult(NODE, "fail", hint)]
    found = {s.get("storage"): s for s in api.get(f"nodes/{node}/storage")}
    results = [CheckResult(NODE, "pass", f"node {node} found")]
    if storage not in found:
        results.append(CheckResult(STORAGE, "fail", f"storage {storage} not found on {node}"))
    elif "images" not in _content(found[storage]):
        hint = f"storage {storage} does not hold images, pick one with Disk image content"
        results.append(CheckResult(STORAGE, "fail", hint))
    else:
        avail = int(found[storage].get("avail") or 0) // 1024**3
        results.append(CheckResult(STORAGE, "pass", f"{avail} GiB free"))
    if snippets not in found:
        results.append(CheckResult(SNIPPETS, "fail", f"storage {snippets} not found on {node}"))
    elif "snippets" not in _content(found[snippets]):
        hint = f"enable Snippets on {snippets}: Datacenter → Storage → {snippets} → Content"
        results.append(CheckResult(SNIPPETS, "fail", hint))
    else:
        results.append(CheckResult(SNIPPETS, "pass", f"snippets enabled on {snippets}"))
    return results


def _bridges(api: proxmox.ProxmoxApi, node: str) -> dict[str, dict]:
    """Return the node's Linux bridges by name, in the order the API lists them."""
    return {
        i.get("iface"): i for i in api.get(f"nodes/{node}/network") if i.get("type") == "bridge"
    }


def _management_interface(interfaces: Iterable[dict]) -> dict | None:
    """Return the interface with a gateway, else the first one with an address."""
    with_cidr = [i for i in interfaces if i.get("cidr")]
    return next((i for i in with_cidr if i.get("gateway")), with_cidr[0] if with_cidr else None)


def _node_address(interfaces: Iterable[dict]) -> str | None:
    """Return the address of the management interface, without the prefix length."""
    found = _management_interface(interfaces)
    return found["cidr"].split("/")[0] if found else None


def _ssh_node(
    api: proxmox.ProxmoxApi,
    node: str | None,
    key: Path,
    jump_host: str,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None,
) -> list[CheckResult]:
    """SSH to the node's own address as the jump host's user; snippets are uploaded there."""
    try:
        interfaces = api.get(f"nodes/{node}/network")
        address = _node_address(interfaces)
    except _ODD_ANSWER as exc:
        return [_unexpected(JUMP_HOST, exc)]
    if address is None:
        return [CheckResult(JUMP_HOST, "fail", f"node {node} has no interface with an address")]
    if bad := _option_host(jump_host) or _option_host(address):
        return bad
    host, _ = split_port(jump_host)
    user = host.split("@")[0] if "@" in host else "root"
    argv = ["ssh", *ssh_direct_args(key, known_hosts), f"{user}@{address}", "true"]
    try:
        runner.run(argv, env=env, quiet=True)
    except RunError:
        hint = f"ssh to the node address {address} failed; the provider uploads snippets there"
        return [CheckResult(JUMP_HOST, "fail", hint)]
    return [CheckResult(JUMP_HOST, "pass", f"ssh to the node address {address} works")]


def _bridge_checks(
    api: proxmox.ProxmoxApi, node: str | None, wanted: list[tuple[str, str | None, bool]]
) -> list[CheckResult]:
    """Check each (result key, bridge name, must carry VLANs) against the node.

    Like olab prepare, a bridge carries VLANs when it is VLAN-aware or has a port.
    """
    try:
        bridges = _bridges(api, node)
    except _ODD_ANSWER as exc:
        return [_unexpected(key, exc) for key, _, _ in wanted]
    results = []
    for key, name, vlans in wanted:
        if name not in bridges:
            results.append(CheckResult(key, "fail", f"bridge {name} not found on {node}"))
        elif vlans and not _carries_vlans(bridges[name]):
            hint = f"bridge {name} must be VLAN-aware or have a physical port"
            results.append(CheckResult(key, "fail", hint))
        else:
            results.append(CheckResult(key, "pass", f"bridge {name} found"))
    return results


def _carries_vlans(bridge: dict) -> bool:
    ports = bridge.get("bridge_ports")
    has_port = isinstance(ports, str) and ports.strip() not in ("", "none")
    return bool(bridge.get("bridge_vlan_aware")) or has_port


def _pure(fn: Callable[..., Any], path: str, *args: Any) -> tuple[Any, list[CheckResult]]:
    """Run a config parser; a ConfigError becomes a fail on its own path."""
    try:
        return fn(*args), []
    except ConfigError as exc:
        return None, [CheckResult(exc.path or path, "fail", exc.message)]
    except (ValueError, TypeError, AttributeError, KeyError):
        return None, [CheckResult(path, "fail", "is not valid, see the config file reference")]


def _networks(
    raw: dict,
    provider: str,
    token: str | None,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None,
) -> list[CheckResult]:
    base = f"providers.{provider}"
    mgmt_key = key(provider, "mgmt")
    if provider == "kvm":
        required: tuple[str, ...] = (
            PRIVATE_KEY,
            KVM_JUMP_HOST,
            *(f"{mgmt_key}.{k}" for k in ("cidr", "gateway", "dns", "range")),
        )
    elif provider == "vmware":
        required = (
            PRIVATE_KEY,
            *(f"{mgmt_key}.{k}" for k in ("cidr", "gateway", "dns", "range")),
            key(provider, "internal.vlan_range"),
        )
    else:
        required = (
            ENDPOINT,
            NODE,
            PRIVATE_KEY,
            JUMP_HOST,
            *(f"{MGMT}.{k}" for k in ("bridge", "cidr", "gateway", "dns", "range")),
            INTERNAL_BRIDGE,
            f"{INTERNAL}.vlan_range",
        )
    if missing := _missing(raw, required):
        return missing
    section = _value(raw, base)
    internal_cidr = key(provider, "internal.cidr")
    mgmt, results = _pure(_mgmt, mgmt_key, section["mgmt"], provider)
    internal, errors = _pure(_internal_cidr, internal_cidr, section, base)
    results += errors
    if provider in ("proxmox", "vmware"):
        vlan_range = key(provider, "internal.vlan_range")
        results += _pure(_int_range, vlan_range, section["internal"]["vlan_range"], vlan_range)[1]
    if provider == "vmware" and _missing(raw, (VSPHERE_SWITCH,)):
        results.append(CheckResult(VSPHERE_SWITCH, "fail", "internal.switch is required"))
    outside = None
    if "outside" in section:
        outside, errors = _pure(_outside, key(provider, "outside"), section["outside"], provider)
        results += errors
    if mgmt is not None and internal is not None and internal.overlaps(mgmt.cidr):
        hint = f"{internal} overlaps mgmt {mgmt.cidr}, pick another block"
        results.append(CheckResult(internal_cidr, "fail", hint))
    if results:
        return results
    if provider == "kvm":
        return _kvm_networks(raw, mgmt, outside, runner, known_hosts, env)
    if provider == "vmware":
        return _vsphere_networks(raw, mgmt, outside, token, runner, known_hosts, env)
    wanted = [
        (MGMT_BRIDGE, mgmt.bridge, False),
        (INTERNAL_BRIDGE, section["internal"]["bridge"], True),
    ]
    if outside is not None:
        wanted.append((OUTSIDE_BRIDGE, outside.bridge, False))
    results = _bridge_checks(_api(raw, token), _value(raw, NODE), wanted)
    if bad := _option_host(_value(raw, JUMP_HOST)):
        return results + bad
    jump = _jump_argv(_key_path(_value(raw, PRIVATE_KEY)), _value(raw, JUMP_HOST), known_hosts)
    return results + _ping_and_sweep(jump, mgmt, provider, runner, env)


def _ping_and_sweep(
    jump: list[str], mgmt: MgmtNet, provider: str, runner: Runner, env: dict[str, str] | None
) -> list[CheckResult]:
    return _ping_gateway(jump, mgmt, provider, runner, env) + _sweep(
        jump, mgmt, provider, runner, env
    )


def _ping_gateway(
    jump: list[str], mgmt: MgmtNet, provider: str, runner: Runner, env: dict[str, str] | None
) -> list[CheckResult]:
    gateway = mgmt.gateway
    where = key(provider, "mgmt.gateway")
    try:
        runner.run([*jump, f"ping -c 1 -W 1 {gateway}"], env=env, quiet=True)
    except RunError:
        hint = f"gateway {gateway} does not answer ping from the jump host"
        return [CheckResult(where, "warn", hint)]
    return [CheckResult(where, "pass", f"gateway {gateway} answers ping")]


def _sweep(
    jump: list[str], mgmt: MgmtNet, provider: str, runner: Runner, env: dict[str, str] | None
) -> list[CheckResult]:
    """Ping the mgmt range from the jump host; an answer means the address is taken."""
    where = key(provider, "mgmt.range")
    first, last = int(mgmt.range_start), int(mgmt.range_end)
    if last - first + 1 > SWEEP_CAP:
        return [CheckResult(where, "warn", "range too large to sweep")]
    try:
        allocated = {v for _, kind, v in used(state_root(), "") if kind == "mgmt"}
    except AllocationError:
        allocated = set()
    addresses = [a for a in _addresses(mgmt.range_start, mgmt.range_end) if a not in allocated]
    if not addresses:
        return []
    loop = " ".join(map(str, addresses))
    command = f"for a in {loop}; do ping -c 1 -W 1 $a >/dev/null 2>&1 && echo $a & done; wait"
    try:
        out = runner.run([*jump, command], env=env, capture=True) or ""
    except RunError:
        return [CheckResult(where, "warn", "could not sweep the range from the jump host")]
    replies = set(out.split())
    if answering := [str(a) for a in addresses if str(a) in replies]:
        hint = f"addresses in the range answer ping: {', '.join(answering)}"
        return [CheckResult(where, "warn", hint)]
    return [CheckResult(where, "pass", "no address in the range answers ping")]


def _vm_ids(raw: dict, token: str | None) -> list[CheckResult]:
    if missing := _missing(raw, (ENDPOINT, VM_ID_RANGE)):
        return missing
    bounds, results = _pure(_int_range, VM_ID_RANGE, _value(raw, VM_ID_RANGE), VM_ID_RANGE)
    if results:
        return results
    lo, hi = bounds
    template = _value(raw, TEMPLATE)
    try:
        resources = _api(raw, token).get("cluster/resources", {"type": "vm"})
        ids = sorted(
            r["vmid"] for r in resources if lo <= r.get("vmid", -1) <= hi and r["vmid"] != template
        )
    except _ODD_ANSWER as exc:
        return [_unexpected(VM_ID_RANGE, exc)]
    if ids:
        first = ", ".join(map(str, ids[:5]))
        hint = f"{len(ids)} VMs already use ids in the range: {first}"
        return [CheckResult(VM_ID_RANGE, "warn", hint)]
    return [CheckResult(VM_ID_RANGE, "pass", "no VM uses an id in the range")]


def _template(api: proxmox.ProxmoxApi, node: str | None, vm_id: int | None) -> list[CheckResult]:
    if vm_id is None:
        hint = "template_vm_id is not set, run `olab prepare` and set it in the config"
        return [CheckResult(TEMPLATE, "fail", hint)]
    try:
        config = api.get(f"nodes/{node}/qemu/{vm_id}/config")
    except ApiError:
        hint = f"template VM {vm_id} not found on {node}, run olab prepare"
        return [CheckResult(TEMPLATE, "fail", hint)]
    if not isinstance(config, dict) or config.get("template") != 1:
        hint = f"VM {vm_id} on {node} is not a template, run olab prepare"
        return [CheckResult(TEMPLATE, "fail", hint)]
    return [CheckResult(TEMPLATE, "pass", f"template VM {vm_id} found on {node}")]


def _kvm_step(
    step: str, raw: dict, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> list[CheckResult]:
    if step == "host":
        return _kvm_host(raw)
    if step == "ssh":
        return _kvm_ssh(raw, runner, known_hosts, env)
    if step == "pool":
        return _kvm_pool(raw, runner, known_hosts, env)
    if step == "networks":
        return _networks(raw, "kvm", None, runner, known_hosts, env)
    if step == "image":
        if missing := _missing(raw, (PRIVATE_KEY, KVM_JUMP_HOST, KVM_POOL)):
            return missing
        return [_image_step(raw, runner, known_hosts, env)]
    return []


def _kvm_host(raw: dict) -> list[CheckResult]:
    """Prove the jump host's ssh port takes a TCP connection."""
    if missing := _missing(raw, (KVM_JUMP_HOST,)):
        return missing
    hostport, port = split_port(str(_value(raw, KVM_JUMP_HOST)))
    host = hostport.rpartition("@")[2]
    port_number = int(port or 22)
    try:
        socket.create_connection((host, port_number), timeout=5).close()
    except OSError as exc:
        hint = f"{host}:{port_number} does not answer: {exc.strerror or exc}"
        return [CheckResult(KVM_JUMP_HOST, "fail", hint)]
    return [CheckResult(KVM_JUMP_HOST, "pass", "ssh port answers")]


def _kvm_remote(
    raw: dict, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> Callable[[str], str]:
    """Return a function that runs a command on the KVM jump host `raw` names."""
    return _kvm_run(
        _key_path(_value(raw, PRIVATE_KEY)), _value(raw, KVM_JUMP_HOST), runner, known_hosts, env
    )


def _kvm_run(
    key: Path, jump_host: str, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> Callable[[str], str]:
    """Return a function that runs a command on the KVM jump host."""
    return lambda command: remote(runner, key, jump_host, known_hosts, env, command)


def _measurement_numa(pcfg: ProviderConfig) -> CheckResult:
    """Whether this host can hold a measurement lab still: on Proxmox and KVM that is NUMA.

    Without it the host scheduler moves a VM's memory between sockets between trials.
    It is the last check of the gate, so a measurement lab still gets every other result.
    """
    where = key(pcfg.name, "numa")
    if pcfg.numa is None:
        return CheckResult(
            where,
            "fail",
            f"a measurement lab needs NUMA placement, set providers.{pcfg.name}.numa "
            "or drop `measurement` from the spec",
        )
    return CheckResult(where, "pass", f"{len(pcfg.numa)} NUMA nodes to pin the lab to")


def _kvm_gate(
    cfg: Config,
    pcfg: ProviderConfig,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None,
    measurement: bool = False,
) -> list[CheckResult]:
    """Run the KVM checks group by group and stop after the first group that fails.

    Warnings are dropped.
    """
    key, jump_host, uri = cfg.ssh_private_key, pcfg.jump_host, pcfg.uri
    run = _kvm_run(key, jump_host, runner, known_hosts, env)
    pool = pcfg.storage_pool or ""
    groups: tuple[Callable[[], list[CheckResult]], ...] = (
        lambda: _ssh_jump(key, jump_host, runner, known_hosts, env, KVM_JUMP_HOST),
        lambda: [_virsh_version(run, uri)],
        lambda: [_dev_kvm(run)],
        lambda: _kvm_pool_state(pool, run, uri),
        lambda: _kvm_net_checks(run, jump_host, pcfg.mgmt, pcfg.outside, uri, gate=True),
        lambda: [_kvm_image(run, pool, jump_host, uri)],
    )
    if measurement:
        groups += (lambda: [_measurement_numa(pcfg)],)
    results: list[CheckResult] = []
    for group in groups:
        results += [r for r in group() if r.status != "warn"]
        if failed(results):
            break
    return results


def _kvm_uri(raw: dict) -> str | None:
    """Return the libvirt uri `raw` names, or None when it names none."""
    uri = _value(raw, KVM_URI)
    return uri if isinstance(uri, str) else None


def _virsh_version(run: Callable[[str], str], uri: str | None) -> CheckResult:
    try:
        run(virsh("version", uri=uri))
    except RunError:
        hint = (
            "virsh failed on the host, install libvirt "
            "(libvirt-clients and libvirt-daemon-system on Debian and Ubuntu)"
        )
        return CheckResult(KVM_JUMP_HOST, "fail", hint)
    return CheckResult(KVM_JUMP_HOST, "pass", "virsh answers")


NO_DEV_KVM = (
    "no /dev/kvm on the host, enable virtualization in the firmware or nested virtualization"
)


def _dev_kvm(run: Callable[[str], str]) -> CheckResult:
    """The provider defines kvm domains with a host-passthrough CPU; libvirt needs /dev/kvm."""
    try:
        run("test -e /dev/kvm")
    except RunError:
        return CheckResult(KVM_JUMP_HOST, "fail", NO_DEV_KVM)
    return CheckResult(KVM_JUMP_HOST, "pass", "/dev/kvm present")


def _kvm_ssh(
    raw: dict, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> list[CheckResult]:
    if missing := _missing(raw, (PRIVATE_KEY, KVM_JUMP_HOST)):
        return missing
    key = _key_path(_value(raw, PRIVATE_KEY))
    jump_host = _value(raw, KVM_JUMP_HOST)
    results = _ssh_jump(key, jump_host, runner, known_hosts, env, KVM_JUMP_HOST)
    if failed(results):
        return results
    run = _kvm_remote(raw, runner, known_hosts, env)
    results.append(_virsh_version(run, _kvm_uri(raw)))
    if results[-1].status == "pass":
        results.append(_dev_kvm(run))
    uri = str(_value(raw, KVM_URI))
    if missing := _missing(raw, (KVM_URI,)):
        results += missing
    elif uri.startswith(("qemu+ssh://", "qemu:///")):
        results.append(CheckResult(KVM_URI, "pass", f"uri {uri}"))
    else:
        hint = "uri must start with qemu+ssh:// or qemu:///"
        results.append(CheckResult(KVM_URI, "fail", hint))
    return results


def _kvm_pool_names(run: Callable[[str], str], uri: str | None) -> list[str]:
    return libvirt_host.names(run(virsh("pool-list", "--all", "--name", uri=uri)))


def _kvm_pool(
    raw: dict, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> list[CheckResult]:
    if missing := _missing(raw, (PRIVATE_KEY, KVM_JUMP_HOST, KVM_POOL)):
        return missing
    if bad := _option_host(_value(raw, KVM_JUMP_HOST), KVM_JUMP_HOST):
        return bad
    run = _kvm_remote(raw, runner, known_hosts, env)
    return _kvm_pool_state(str(_value(raw, KVM_POOL)), run, _kvm_uri(raw))


def _kvm_pool_state(name: str, run: Callable[[str], str], uri: str | None) -> list[CheckResult]:
    """Check the pool exists, is a dir, fs or netfs pool with a path, and is active.

    virsh pool-info prints its keys in the host's language, so the active pool list
    decides; pool-info only adds the free space and the autostart warning when it reads.
    """
    try:
        xml = run(virsh("pool-dumpxml", name, uri=uri))
    except RunError:
        try:
            found = ", ".join(_kvm_pool_names(run, uri)) or "none"
        except RunError:
            found = "none"
        return [CheckResult(KVM_POOL, "fail", f"pool {name} not found, the host has {found}")]
    kind, path = libvirt_host.pool(xml)
    if kind == "":
        hint = f"virsh pool-dumpxml {name} returned no pool XML"
        return [CheckResult(KVM_POOL, "fail", hint)]
    if problem := libvirt_host.pool_problem(name, kind, path):
        return [CheckResult(KVM_POOL, "fail", problem)]
    try:
        active = libvirt_host.names(run(virsh("pool-list", "--name", uri=uri)))
    except RunError:
        return [CheckResult(KVM_POOL, "fail", "virsh pool-list failed on the host")]
    if name not in active:
        hint = f"pool {name} is not active, run virsh pool-start {name}"
        return [CheckResult(KVM_POOL, "fail", hint)]
    try:
        info = libvirt_host.pool_info(run(virsh("pool-info", name, uri=uri)))
    except RunError:
        info = {}
    results = []
    if info.get("Autostart") == "no":
        hint = f"pool {name} does not autostart, run virsh pool-autostart {name}"
        results.append(CheckResult(KVM_POOL, "warn", hint))
    free = info.get("Available")
    results.append(
        CheckResult(KVM_POOL, "pass", f"{free} free" if free else f"pool {name} is active")
    )
    return results


def _pool_choices(
    raw: dict, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> dict[str, Any]:
    if _missing(raw, (PRIVATE_KEY, KVM_JUMP_HOST)) or _option_host(_value(raw, KVM_JUMP_HOST)):
        return {}
    try:
        run = _kvm_remote(raw, runner, known_hosts, env)
        return {"pools": _kvm_pool_names(run, _kvm_uri(raw))}
    except RunError:
        return {}


def _kvm_network_names(
    run: Callable[[str], str], uri: str | None, active: bool = False
) -> list[str]:
    """Return the libvirt network names, or only the active ones."""
    listing = ("net-list", "--name") if active else ("net-list", "--all", "--name")
    return libvirt_host.names(run(virsh(*listing, uri=uri)))


def _kvm_bridge_names(run: Callable[[str], str]) -> list[str]:
    return libvirt_host.bridges(run(command("ip", "-j", "link", "show", "type", "bridge")))


def _kvm_networks(
    raw: dict,
    mgmt: MgmtNet,
    outside: OutsideNet | None,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None,
) -> list[CheckResult]:
    """Check the chosen bridges and libvirt networks exist, then ping over the jump host."""
    jump_host = _value(raw, KVM_JUMP_HOST)
    if bad := _option_host(jump_host, KVM_JUMP_HOST):
        return bad
    run = _kvm_remote(raw, runner, known_hosts, env)
    results = _kvm_net_checks(run, jump_host, mgmt, outside, _kvm_uri(raw), gate=False)
    # Nothing answers on a network that does not exist, and nothing pings when ssh failed.
    if any(r.status == "warn" or r.key == KVM_JUMP_HOST for r in results):
        return results
    jump = _jump_argv(_key_path(_value(raw, PRIVATE_KEY)), jump_host, known_hosts)
    return results + _ping_and_sweep(jump, mgmt, "kvm", runner, env)


def _kvm_net_checks(
    run: Callable[[str], str],
    jump_host: str,
    mgmt: MgmtNet,
    outside: OutsideNet | None,
    uri: str | None,
    gate: bool,
) -> list[CheckResult]:
    """Check the mgmt and outside bridges or libvirt networks exist on the host.

    Bridges are read only when one is configured: the wizard lists them with ip, the
    gate tests each one in /sys and needs no iproute2. A configured libvirt network
    must be active. A missing mgmt network warns in the wizard, where olab prepare
    has not run yet, and fails in the gate.
    """
    wanted = [("mgmt", mgmt), *([("outside", outside)] if outside is not None else [])]
    bridges: list[str] = []
    if not gate and (first := next((w for w, net in wanted if net.bridge), None)):
        try:
            bridges = _kvm_bridge_names(run)
        except RunError:
            return [_ip_failure(run, jump_host, key("kvm", f"{first}.bridge"))]
    networks: list[str] = []
    active: list[str] = []
    if any(not net.bridge for _, net in wanted):
        try:
            networks = _kvm_network_names(run, uri)
            active = _kvm_network_names(run, uri, active=True)
        except RunError:
            hint = f"ssh to {jump_host} failed while listing networks"
            return [CheckResult(KVM_JUMP_HOST, "fail", hint)]
    results = []
    for where, net in wanted:
        if net.bridge:
            results.append(_kvm_bridge(run, where, net.bridge, bridges, gate))
        else:
            results.append(_kvm_network(where, str(net.network), networks, active, gate))
    return results


def _ip_failure(run: Callable[[str], str], jump_host: str, path: str) -> CheckResult:
    """Blame ssh when the jump host does not answer, else the missing iproute2."""
    try:
        run("true")
    except RunError:
        hint = f"ssh to {jump_host} failed while listing bridges"
        return CheckResult(KVM_JUMP_HOST, "fail", hint)
    return CheckResult(path, "fail", "ip failed on the host, install iproute2")


def _kvm_bridge(
    run: Callable[[str], str], where: str, name: str, bridges: list[str], gate: bool
) -> CheckResult:
    path = key("kvm", f"{where}.bridge")
    if gate:
        try:
            run(command("test", "-d", f"/sys/class/net/{name}/bridge"))
        except RunError:
            return CheckResult(path, "fail", f"bridge {name} not found on the host")
        return CheckResult(path, "pass", f"bridge {name} found")
    if name in bridges:
        return CheckResult(path, "pass", f"bridge {name} found")
    listed = ", ".join(bridges) or "none"
    return CheckResult(path, "fail", f"bridge {name} not found, the host has {listed}")


def _kvm_network(
    where: str, name: str, networks: list[str], active: list[str], gate: bool
) -> CheckResult:
    path = key("kvm", f"{where}.network")
    if name in networks and name in active:
        return CheckResult(path, "pass", f"network {name} found")
    if name in networks:
        hint = f"network {name} is not active, run virsh net-start {name}"
        return CheckResult(path, "fail", hint)
    if where == "mgmt" and gate:
        hint = f"network {name} does not exist, run olab prepare --provider kvm"
        return CheckResult(path, "fail", hint)
    if where == "mgmt":
        hint = f"network {name} does not exist yet, olab prepare --provider kvm creates it as NAT"
        return CheckResult(path, "warn", hint)
    listed = ", ".join(networks) or "none"
    return CheckResult(path, "fail", f"network {name} not found, the host has {listed}")


def _kvm_image(
    run: Callable[[str], str], pool: str, jump_host: str, uri: str | None, gate: bool = True
) -> CheckResult:
    """Check the base image volume is in the pool; a missing one warns outside the gate."""
    try:
        volumes = libvirt_host.volume_names(run(virsh("vol-list", pool, uri=uri)))
    except RunError:
        return CheckResult(KVM_POOL, "fail", f"ssh to {jump_host} failed")
    if f"{BASE_IMAGE.name}.qcow2" in volumes:
        return CheckResult(KVM_POOL, "pass", f"base image {BASE_IMAGE.name} in pool {pool}")
    if gate:
        hint = f"base image not in pool {pool}, run olab prepare --provider kvm"
        return CheckResult(KVM_POOL, "fail", hint)
    hint = (
        f"base image not in pool {pool} yet, "
        "run olab prepare --provider kvm after Save, then Check image"
    )
    return CheckResult(KVM_POOL, "warn", hint)


def _kvm_network_choices(
    raw: dict, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> dict[str, Any]:
    if _missing(raw, (PRIVATE_KEY, KVM_JUMP_HOST)) or _option_host(_value(raw, KVM_JUMP_HOST)):
        return {}
    run = _kvm_remote(raw, runner, known_hosts, env)
    bridge = _value(raw, key("kvm", "mgmt.bridge"))
    network = _value(raw, key("kvm", "mgmt.network"))
    uri = _kvm_uri(raw)
    try:
        bridges = _kvm_bridge_names(run)
        networks = _kvm_network_names(run, uri)
        cidr = gateway = None
        if bridge and bridge in bridges:
            address = libvirt_host.bridge_address(run(command("ip", "-j", "addr", "show", bridge)))
            if address is not None:
                # The host's own address on the bridge routes nothing; ask for its default route.
                cidr = address[0]
                route = run(command("ip", "-j", "route", "show", "default", "dev", bridge))
                gateway = libvirt_host.default_gateway(route)
        elif network and network in networks:
            address = libvirt_host.network_address(run(virsh("net-dumpxml", network, uri=uri)))
            if address is not None:
                cidr, gateway = address
    except RunError:
        return {}
    suggested: dict[str, Any] = {}
    if cidr is not None:
        suggested["cidr"] = cidr
    if gateway is not None:
        suggested.update(gateway=gateway, dns=[gateway])
    return {"bridges": bridges, "networks": networks, "suggested": suggested}


def _vmware_step(
    step: str,
    raw: dict,
    password: str | None,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None,
) -> list[CheckResult]:
    if step == "host":
        return _vsphere_host(raw)
    if step == "secret":
        return _vsphere_secret(raw, password)
    if step == "ssh":
        if missing := _missing(raw, (PRIVATE_KEY,)):
            return missing
        key_path = _key_path(_value(raw, PRIVATE_KEY))
        jump_host = _value(raw, VSPHERE_JUMP_HOST)
        if jump_host == "":
            return [CheckResult(VSPHERE_JUMP_HOST, "fail", EMPTY_JUMP_HOST)]
        if jump_host is None:
            return _no_jump_host_keys(raw, key_path)
        return _ssh_jump(key_path, jump_host, runner, known_hosts, env, VSPHERE_JUMP_HOST)
    if step == "placement":
        return _vsphere_placement(raw, password)
    if step == "networks":
        return _networks(raw, "vmware", password, runner, known_hosts, env)
    if step == "template":
        return _vsphere_template(raw, password)
    return []


def _vsphere_host(raw: dict) -> list[CheckResult]:
    """Prove the vSphere API answers; the version document needs no login."""
    if missing := _missing(raw, (VSPHERE_SERVER,)):
        return missing
    return _vsphere_probe(_value(raw, VSPHERE_SERVER), bool(_value(raw, VSPHERE_INSECURE)))


def _vsphere_probe(server: str | None, insecure: bool) -> list[CheckResult]:
    try:
        version = vsphere_host.probe(server, insecure)
    except VsphereError as exc:
        where = VSPHERE_INSECURE if exc.message == CERTIFICATE_NOT_TRUSTED else VSPHERE_SERVER
        return [CheckResult(where, "fail", exc.message)]
    return [CheckResult(VSPHERE_SERVER, "pass", f"vSphere API answers, version {version}")]


def _vsphere_secret(raw: dict, password: str | None) -> list[CheckResult]:
    """Log in with the password and check the user holds the privileges olab needs."""
    return _vsphere_read(raw, password, VSPHERE_USER, _vsphere_privileges)


def _vsphere_privileges(inventory: vsphere_host.Inventory) -> list[CheckResult]:
    if lacking := sorted(vsphere_host.REQUIRED_PRIVILEGES - inventory.privileges()):
        return [CheckResult(VSPHERE_USER, "fail", f"user lacks {', '.join(lacking)}")]
    return [CheckResult(VSPHERE_USER, "pass", "login works, user may manage VMs")]


def _vsphere_open(
    raw: dict, password: str | None
) -> tuple[vsphere_host.Inventory | None, list[CheckResult]]:
    """Log in to the vCenter `raw` names; the caller closes the inventory it gets."""
    if missing := _missing(raw, (VSPHERE_SERVER, VSPHERE_USER)):
        return None, missing
    if password is None:
        env = _value(raw, VSPHERE_PASSWORD_ENV) or DEFAULT_PASSWORD_ENV
        hint = f"paste the password, or export {env} before starting olab web"
        return None, [CheckResult(VSPHERE_PASSWORD_ENV, "fail", hint)]
    return _vsphere_login(
        _value(raw, VSPHERE_SERVER),
        _value(raw, VSPHERE_USER),
        password,
        bool(_value(raw, VSPHERE_INSECURE)),
    )


def _vsphere_login(
    server: str, user: str, password: str, insecure: bool
) -> tuple[vsphere_host.Inventory | None, list[CheckResult]]:
    try:
        return vsphere_host.connect(server, user, password, insecure), []
    except VsphereError as exc:
        return None, [CheckResult(VSPHERE_USER, "fail", exc.message)]


def _vsphere_read(
    raw: dict,
    password: str | None,
    where: str,
    read: Callable[[vsphere_host.Inventory], list[CheckResult]],
) -> list[CheckResult]:
    """Open the inventory, run `read` on it and close it; a lookup error fails on `where`."""
    inventory, results = _vsphere_open(raw, password)
    if inventory is None:
        return results
    try:
        return read(inventory)
    except VsphereError as exc:
        return [CheckResult(where, "fail", exc.message)]
    finally:
        inventory.close()


def _vsphere_placement(raw: dict, password: str | None) -> list[CheckResult]:
    required = (VSPHERE_DATACENTER, VSPHERE_CLUSTER, VSPHERE_DATASTORE, VSPHERE_FOLDER)
    if missing := _missing(raw, required):
        return missing
    return _vsphere_read(
        raw, password, VSPHERE_DATACENTER, lambda inventory: _placement(raw, inventory)
    )


def _placement(raw: dict, inventory: vsphere_host.Inventory) -> list[CheckResult]:
    dc = str(_value(raw, VSPHERE_DATACENTER))
    cluster = str(_value(raw, VSPHERE_CLUSTER))
    results = _vsphere_datacenter(inventory, dc, cluster, str(_value(raw, VSPHERE_DATASTORE)))
    if results[0].status == "fail":
        return results
    results.append(_vsphere_folder(inventory, dc, str(_value(raw, VSPHERE_FOLDER)), gate=False))
    if results[1].status == "fail":
        return results
    return results + [_vsphere_host_in(inventory, dc, cluster, _value(raw, VSPHERE_HOST))]


def _vsphere_datacenter(
    inventory: vsphere_host.Inventory, dc: str, cluster: str, datastore: str
) -> list[CheckResult]:
    """Check the datacenter, then the cluster and the datastore in it."""
    names = inventory.datacenters()
    if dc not in names:
        hint = f"datacenter {dc} not found, vCenter has {', '.join(names) or 'none'}"
        return [CheckResult(VSPHERE_DATACENTER, "fail", hint)]
    results = [CheckResult(VSPHERE_DATACENTER, "pass", f"datacenter {dc} found")]
    if cluster in inventory.clusters(dc):
        results.append(CheckResult(VSPHERE_CLUSTER, "pass", f"cluster {cluster} found"))
    else:
        results.append(CheckResult(VSPHERE_CLUSTER, "fail", f"cluster {cluster} not in {dc}"))
    free = dict(inventory.datastores(dc))
    if datastore in free:
        results.append(CheckResult(VSPHERE_DATASTORE, "pass", f"{free[datastore]} GiB free"))
    else:
        hint = f"datastore {datastore} not in {dc}"
        results.append(CheckResult(VSPHERE_DATASTORE, "fail", hint))
    return results


def _vsphere_folder(
    inventory: vsphere_host.Inventory, dc: str, folder: str, gate: bool
) -> CheckResult:
    """A missing folder warns in the wizard, where olab prepare has not run yet; the gate fails."""
    if folder.strip("/") in inventory.folders(dc):
        return CheckResult(VSPHERE_FOLDER, "pass", f"folder {folder} found")
    if gate:
        hint = f"folder {folder} does not exist, run olab prepare --provider vmware"
        return CheckResult(VSPHERE_FOLDER, "fail", hint)
    hint = f"folder {folder} does not exist yet, olab prepare --provider vmware creates it"
    return CheckResult(VSPHERE_FOLDER, "warn", hint)


def _vsphere_host_in(
    inventory: vsphere_host.Inventory, dc: str, cluster: str, host: str | None
) -> CheckResult:
    """Check the host is in the cluster; without one, DRS has to place the VMs."""
    if host:
        if host in inventory.hosts(dc, cluster):
            return CheckResult(VSPHERE_HOST, "pass", f"host {host} in cluster {cluster}")
        return CheckResult(VSPHERE_HOST, "fail", f"host {host} not in cluster {cluster}")
    if inventory.drs_enabled(dc, cluster):
        return CheckResult(VSPHERE_HOST, "pass", f"DRS places the VMs in cluster {cluster}")
    hint = f"cluster {cluster} has no DRS, set host or enable DRS"
    return CheckResult(VSPHERE_HOST, "warn", hint)


def _vsphere_networks(
    raw: dict,
    mgmt: MgmtNet,
    outside: OutsideNet | None,
    password: str | None,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None,
) -> list[CheckResult]:
    """Check the port groups and the switch exist, then ping over the jump host."""
    if missing := _missing(raw, (VSPHERE_DATACENTER,)):
        results = missing
    else:
        dc = str(_value(raw, VSPHERE_DATACENTER))
        wanted = [(VSPHERE_MGMT_PORTGROUP, mgmt.portgroup)]
        if outside is not None:
            wanted.append((VSPHERE_OUTSIDE_PORTGROUP, outside.portgroup))

        def read(inventory: vsphere_host.Inventory) -> list[CheckResult]:
            found = [_vsphere_portgroup(inventory, dc, where, name) for where, name in wanted]
            return found + [_vsphere_switch(inventory, dc, _value(raw, VSPHERE_SWITCH))]

        results = _vsphere_read(raw, password, VSPHERE_MGMT_PORTGROUP, read)
    jump_host = _value(raw, VSPHERE_JUMP_HOST)
    if jump_host == "":
        return [*results, CheckResult(VSPHERE_JUMP_HOST, "fail", EMPTY_JUMP_HOST)]
    if jump_host is None:
        return [*results, CheckResult(VSPHERE_JUMP_HOST, "warn", NO_JUMP_PING)]
    if bad := _option_host(jump_host, VSPHERE_JUMP_HOST):
        return results + bad
    jump = _jump_argv(_key_path(_value(raw, PRIVATE_KEY)), jump_host, known_hosts)
    return results + _ping_and_sweep(jump, mgmt, "vmware", runner, env)


def _vsphere_portgroup(
    inventory: vsphere_host.Inventory, dc: str, where: str, name: str | None
) -> CheckResult:
    if name in inventory.portgroups(dc):
        return CheckResult(where, "pass", f"port group {name} found")
    return CheckResult(where, "fail", f"port group {name} not in {dc}")


def _vsphere_switch(inventory: vsphere_host.Inventory, dc: str, switch: str | None) -> CheckResult:
    if switch in inventory.switches(dc):
        return CheckResult(VSPHERE_SWITCH, "pass", f"switch {switch} found")
    return CheckResult(VSPHERE_SWITCH, "fail", f"switch {switch} not in {dc}")


def _template_name(raw: dict) -> str:
    """The template `raw` names, else the one olab prepare deploys."""
    return str(_value(raw, VSPHERE_TEMPLATE) or BASE_IMAGE.name)


def _vsphere_template(raw: dict, password: str | None) -> list[CheckResult]:
    if missing := _missing(raw, (VSPHERE_DATACENTER,)):
        return missing
    dc = str(_value(raw, VSPHERE_DATACENTER))
    name = _template_name(raw)
    return _vsphere_read(
        raw,
        password,
        VSPHERE_TEMPLATE,
        lambda inventory: [_vsphere_template_kind(inventory, dc, name, gate=False)],
    )


def _vsphere_template_kind(
    inventory: vsphere_host.Inventory, dc: str, name: str, gate: bool
) -> CheckResult:
    """A template not deployed warns in the wizard, where olab prepare runs after Save."""
    kind = inventory.template(dc, name)
    if kind == "template":
        return CheckResult(VSPHERE_TEMPLATE, "pass", f"template {name} found")
    if kind == "vm":
        hint = f"{name} is a VM, not a template, run olab prepare --provider vmware again"
        return CheckResult(VSPHERE_TEMPLATE, "fail", hint)
    if gate:
        hint = f"template {name} not deployed, run olab prepare --provider vmware"
        return CheckResult(VSPHERE_TEMPLATE, "fail", hint)
    hint = (
        f"template {name} not deployed yet, "
        "run olab prepare --provider vmware after Save, then Check template"
    )
    return CheckResult(VSPHERE_TEMPLATE, "warn", hint)


def _vsphere_gate(
    cfg: Config,
    pcfg: ProviderConfig,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None,
    measurement: bool = False,
    lab_memory_mib: int = 0,
) -> list[CheckResult]:
    """Run the vSphere checks group by group and stop after the first group that fails.

    One login serves every inventory group. Warnings are dropped.
    """
    key_path, jump_host = cfg.ssh_private_key, pcfg.jump_host
    if jump_host is None:
        # olab reaches a gateway lab on the gateway's outside address, not over SSH here.
        results = _private_key(key_path)
    else:
        results = _ssh_jump(key_path, jump_host, runner, known_hosts, env, VSPHERE_JUMP_HOST)
    if failed(results):
        return results
    results += _vsphere_probe(pcfg.server, pcfg.insecure)
    if failed(results):
        return results
    try:
        password = pcfg.secret()
    except ConfigError as exc:
        return [*results, CheckResult(VSPHERE_PASSWORD_ENV, "fail", exc.message)]
    inventory, errors = _vsphere_login(str(pcfg.server), str(pcfg.user), password, pcfg.insecure)
    if inventory is None:
        return results + errors
    # The gate proves the login only; the wizard's password step reads the privileges.
    results.append(CheckResult(VSPHERE_USER, "pass", "login works"))
    try:
        return results + _vsphere_inventory_gate(pcfg, inventory, measurement, lab_memory_mib)
    finally:
        inventory.close()


def _vsphere_measurement(
    inventory: vsphere_host.Inventory,
    dc: str,
    cluster: str,
    host: str | None,
    lab_memory_mib: int,
) -> CheckResult:
    """Check vCenter will let olab hold this lab still, naming the first thing that stops it."""
    drop = "or drop `measurement` from the spec"
    if not host:
        return CheckResult(
            VSPHERE_MEASUREMENT,
            "fail",
            "a measurement lab must name the ESXi host it runs on, "
            f"set providers.vmware.host {drop}",
        )
    if not inventory.drs_enabled(dc, cluster):
        return CheckResult(
            VSPHERE_MEASUREMENT,
            "fail",
            f"cluster {cluster} has DRS disabled, so a per-VM DRS override would do nothing; "
            f"enable DRS on the cluster {drop}",
        )
    # Read the cluster, not the root folder. vCenter reports the privileges that propagate
    # from above as well as the ones granted on the cluster itself, so a root grant is
    # covered, while a grant made only on the cluster would be invisible at the root.
    held = inventory.privileges((dc, cluster))
    if lacking := sorted(vsphere_host.MEASUREMENT_PRIVILEGES - held):
        return CheckResult(
            VSPHERE_MEASUREMENT,
            "fail",
            f"a measurement lab needs {', '.join(lacking)} on cluster {cluster}; "
            f"ask for them {drop}",
        )
    # The reservation is admitted or refused when tofu creates the VMs, by which time the
    # lab is half up. The host's size is the part olab can rule out before it creates
    # anything; what other VMs have already reserved on it, it cannot see.
    built = inventory.host_memory_mib(dc, cluster, host)
    if lab_memory_mib > built:
        return CheckResult(
            VSPHERE_MEASUREMENT,
            "fail",
            f"the lab reserves {lab_memory_mib // 1024} GiB and {host} is built with "
            f"{built // 1024} GiB; use a bigger host, a smaller lab {drop}",
        )
    return CheckResult(VSPHERE_MEASUREMENT, "pass", f"DRS may not move the lab's VMs off {host}")


def _vsphere_inventory_gate(
    pcfg: ProviderConfig,
    inventory: vsphere_host.Inventory,
    measurement: bool = False,
    lab_memory_mib: int = 0,
) -> list[CheckResult]:
    """The gate's groups that read the inventory; a lookup error fails on the group's key."""
    dc, cluster = str(pcfg.datacenter), str(pcfg.cluster)
    groups: list[tuple[str, Callable[[], list[CheckResult]]]] = [
        (
            VSPHERE_DATACENTER,
            lambda: _vsphere_datacenter(inventory, dc, cluster, str(pcfg.datastore)),
        ),
    ]
    if pcfg.host:
        groups.append((VSPHERE_HOST, lambda: [_vsphere_host_in(inventory, dc, cluster, pcfg.host)]))
    groups += [
        (VSPHERE_SWITCH, lambda: [_vsphere_switch(inventory, dc, pcfg.switch)]),
        (
            VSPHERE_MGMT_PORTGROUP,
            lambda: [
                _vsphere_portgroup(inventory, dc, VSPHERE_MGMT_PORTGROUP, pcfg.mgmt.portgroup)
            ],
        ),
    ]
    if pcfg.outside is not None:
        outside = pcfg.outside.portgroup
        groups.append(
            (
                VSPHERE_OUTSIDE_PORTGROUP,
                lambda: [_vsphere_portgroup(inventory, dc, VSPHERE_OUTSIDE_PORTGROUP, outside)],
            )
        )
    name = pcfg.template or BASE_IMAGE.name
    groups += [
        (VSPHERE_FOLDER, lambda: [_vsphere_folder(inventory, dc, str(pcfg.folder), gate=True)]),
        (VSPHERE_TEMPLATE, lambda: [_vsphere_template_kind(inventory, dc, name, gate=True)]),
    ]
    if measurement:
        groups.append(
            (
                VSPHERE_MEASUREMENT,
                lambda: [_vsphere_measurement(inventory, dc, cluster, pcfg.host, lab_memory_mib)],
            )
        )
    results: list[CheckResult] = []
    for where, group in groups:
        try:
            found = group()
        except VsphereError as exc:
            found = [CheckResult(where, "fail", exc.message)]
        results += [r for r in found if r.status != "warn"]
        if failed(results):
            break
    return results


def _pick(wanted: Any, names: list[str]) -> str | None:
    """`wanted` when the inventory has it, else the first name; a typo keeps the dropdowns."""
    if wanted in names:
        return wanted
    return names[0] if names else None


def _vsphere_choices(step: str, raw: dict, password: str | None) -> dict[str, Any]:
    """Read the dropdowns of the placement and networks steps; {} when the vCenter does not."""
    if step not in ("placement", "networks"):
        return {}
    inventory, _ = _vsphere_open(raw, password)
    if inventory is None:
        return {}
    try:
        datacenters = inventory.datacenters()
        dc = _pick(_value(raw, VSPHERE_DATACENTER), datacenters)
        if dc is None:
            return {}
        if step == "networks":
            return {"portgroups": inventory.portgroups(dc), "switches": inventory.switches(dc)}
        clusters = inventory.clusters(dc)
        cluster = _pick(_value(raw, VSPHERE_CLUSTER), clusters)
        return {
            "datacenters": datacenters,
            "clusters": clusters,
            "datastores": [
                {"name": name, "free_gib": free} for name, free in inventory.datastores(dc)
            ],
            "folders": inventory.folders(dc),
            "hosts": inventory.hosts(dc, cluster) if cluster else [],
            "drs": inventory.drs_enabled(dc, cluster) if cluster else False,
        }
    except VsphereError:
        return {}
    finally:
        inventory.close()
