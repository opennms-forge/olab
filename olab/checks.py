# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Checks of a Proxmox host against the config the wizard holds.

Each step returns CheckResults keyed by the config path it covers. The token is
passed to the API client only; it never appears in a result.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from ipaddress import IPv4Interface
from pathlib import Path
from typing import Any, Literal

from olab import proxmox
from olab.allocate import AllocationError, _addresses, used
from olab.config import (
    Config,
    ConfigError,
    MgmtNet,
    ProviderConfig,
    _int_range,
    _internal_cidr,
    _key_path,
    _mgmt,
    _outside,
)
from olab.proxmox import ApiError
from olab.run import RunError, Runner
from olab.sshargs import split_port, ssh_direct_args
from olab.state import state_root

STEPS: tuple[str, ...] = ("host", "token", "ssh", "node", "networks", "vm_ids", "save")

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

_PVE = "providers.proxmox"
ENDPOINT = f"{_PVE}.endpoint"
INSECURE = f"{_PVE}.insecure"
TOKEN_ENV = f"{_PVE}.api_token_env"
JUMP_HOST = f"{_PVE}.jump_host"
PRIVATE_KEY = "ssh_private_key"
NODE = f"{_PVE}.node"
STORAGE = f"{_PVE}.storage"
SNIPPETS = f"{_PVE}.snippets_datastore"
MGMT = f"{_PVE}.mgmt"
MGMT_BRIDGE = f"{MGMT}.bridge"
INTERNAL = f"{_PVE}.internal"
INTERNAL_BRIDGE = f"{INTERNAL}.bridge"
OUTSIDE_BRIDGE = f"{_PVE}.outside.bridge"
TEMPLATE = f"{_PVE}.template_vm_id"
VM_ID_RANGE = f"{_PVE}.vm_id_range"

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
) -> list[CheckResult]:
    """Run one wizard step's checks against the host `raw` describes.

    `env` is the environment of each ssh run; pass one without the token variable.
    """
    if step == "host":
        return _host(raw)
    if step == "token":
        return _token(raw, token)
    if step == "ssh":
        return _ssh(raw, runner, known_hosts, env)
    if step == "node":
        return _node(raw, token, runner, known_hosts, env)
    if step == "networks":
        return _networks(raw, token, runner, known_hosts, env)
    if step == "vm_ids":
        return _vm_ids(raw, token)
    return []


def choices(step: str, raw: dict, token: str | None) -> dict[str, Any]:
    """Return what the wizard page fills its dropdowns and prefills from for `step`."""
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


def find_template(raw: dict, token: str | None) -> dict[str, Any]:
    """Look for the template VM on the node `raw` names, for the wizard to prefill."""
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


def gate(
    cfg: Config,
    pcfg: ProviderConfig,
    runner: Runner,
    known_hosts: Path,
    env: dict[str, str] | None = None,
) -> list[CheckResult]:
    """Run the deterministic checks `olab up` needs to pass on a Proxmox host.

    Pings and the VM id listing are left out: they only warn. `env` is the
    environment of each ssh run; pass one without the token variable.
    """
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


def _option_host(value: str) -> list[CheckResult]:
    """Fail a host value ssh would read as an option, or return no result."""
    if str(value).startswith("-"):
        return [CheckResult(JUMP_HOST, "fail", f"{value} is not a host name")]
    return []


def _jump_argv(key: Path, jump_host: str, known_hosts: Path) -> list[str]:
    """Return the ssh argv up to and including the jump host, ready for a remote command."""
    host, port = split_port(jump_host)
    argv = ["ssh", *ssh_direct_args(key, known_hosts)]
    if port:
        argv += ["-p", port]
    return [*argv, host]


def _ssh_jump(
    key: Path, jump_host: str, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> list[CheckResult]:
    if bad := _option_host(jump_host):
        return bad
    if not key.is_file():
        hint = f"{key} not found, run ssh-keygen -t ed25519 -f {key}"
        return [CheckResult(PRIVATE_KEY, "fail", hint)]
    host, port = split_port(jump_host)
    try:
        runner.run([*_jump_argv(key, jump_host, known_hosts), "true"], env=env, quiet=True)
    except RunError:
        copy_id = f"ssh-copy-id -i {key}.pub {f'-p {port} ' if port else ''}{host}"
        return [CheckResult(JUMP_HOST, "fail", f"ssh as {host} failed, run {copy_id}")]
    return [CheckResult(JUMP_HOST, "pass", f"ssh as {host} works")]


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
        return None, [CheckResult(path, "fail", "is not valid, see docs/config.example.yml")]


def _networks(
    raw: dict, token: str | None, runner: Runner, known_hosts: Path, env: dict[str, str] | None
) -> list[CheckResult]:
    required = (
        *(f"{MGMT}.{k}" for k in ("bridge", "cidr", "gateway", "dns", "range")),
        INTERNAL_BRIDGE,
        f"{INTERNAL}.vlan_range",
    )
    if missing := _missing(raw, (ENDPOINT, NODE, PRIVATE_KEY, JUMP_HOST, *required)):
        return missing
    section = _value(raw, _PVE)
    mgmt, results = _pure(_mgmt, MGMT, section["mgmt"], "proxmox")
    internal, errors = _pure(_internal_cidr, f"{INTERNAL}.cidr", section, _PVE)
    results += errors
    vlan_range = f"{INTERNAL}.vlan_range"
    results += _pure(_int_range, vlan_range, section["internal"]["vlan_range"], vlan_range)[1]
    outside = None
    if "outside" in section:
        outside, errors = _pure(_outside, f"{_PVE}.outside", section["outside"], "proxmox")
        results += errors
    if mgmt is not None and internal is not None and internal.overlaps(mgmt.cidr):
        hint = f"{internal} overlaps mgmt {mgmt.cidr}, pick another block"
        results.append(CheckResult(f"{INTERNAL}.cidr", "fail", hint))
    if results:
        return results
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
    return results + _ping_gateway(jump, mgmt, runner, env) + _sweep(jump, mgmt, runner, env)


def _ping_gateway(
    jump: list[str], mgmt: MgmtNet, runner: Runner, env: dict[str, str] | None
) -> list[CheckResult]:
    gateway = mgmt.gateway
    try:
        runner.run([*jump, f"ping -c 1 -W 1 {gateway}"], env=env, quiet=True)
    except RunError:
        hint = f"gateway {gateway} does not answer ping from the jump host"
        return [CheckResult(f"{MGMT}.gateway", "warn", hint)]
    return [CheckResult(f"{MGMT}.gateway", "pass", f"gateway {gateway} answers ping")]


def _sweep(
    jump: list[str], mgmt: MgmtNet, runner: Runner, env: dict[str, str] | None
) -> list[CheckResult]:
    """Ping the mgmt range from the jump host; an answer means the address is taken."""
    key = f"{MGMT}.range"
    first, last = int(mgmt.range_start), int(mgmt.range_end)
    if last - first + 1 > SWEEP_CAP:
        return [CheckResult(key, "warn", "range too large to sweep")]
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
        return [CheckResult(key, "warn", "could not sweep the range from the jump host")]
    replies = set(out.split())
    if answering := [str(a) for a in addresses if str(a) in replies]:
        hint = f"addresses in the range answer ping: {', '.join(answering)}"
        return [CheckResult(key, "warn", hint)]
    return [CheckResult(key, "pass", "no address in the range answers ping")]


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
