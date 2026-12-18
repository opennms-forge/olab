# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import copy
import json
import socket

import pytest
import yaml

from olab import vsphere_host
from olab.checks import (
    GUEST_AGENT_PRIVILEGES,
    MGMT_BRIDGE,
    NO_JUMP_HOST,
    REQUIRED_PRIVILEGES,
    STEPS,
    STEPS_VMWARE,
    check_step,
    choices,
    find_image,
    find_template,
    gate,
    provider_of,
    steps_for,
)
from olab.config import load_config
from olab.image import BASE_IMAGE
from olab.proxmox import ApiError
from olab.results import CheckResult, failed, key
from olab.run import RunError
from olab.vsphere_host import CERTIFICATE_NOT_TRUSTED, VsphereError
from tests.helpers import (
    EXAMPLE,
    EXAMPLE_API,
    EXAMPLE_INVENTORY,
    KVM_HOST,
    TOKEN,
    FakeInventory,
    FakeRunner,
    kvm_host,
)

EXAMPLE_RAW = yaml.safe_load(EXAMPLE.read_text())


KNOWN = EXAMPLE.parent / "known_hosts"


def raw_with_key(tmp_path, jump_host=None):
    key = tmp_path / "id_ed25519"
    key.write_text("not a real key\n")
    raw = copy.deepcopy(EXAMPLE_RAW)
    raw["ssh_private_key"] = str(key)
    if jump_host:
        raw["providers"]["proxmox"]["jump_host"] = jump_host
    return raw


def test_host_passes_when_the_api_answers(fake_api):
    r = check_step("host", EXAMPLE_RAW, None, FakeRunner(), KNOWN)
    assert r == [CheckResult("providers.proxmox.endpoint", "pass", "Proxmox API answers")]


def test_host_passes_on_a_host_that_rejects_version_without_a_token(fake_api):
    # Proxmox VE answers 401 to an unauthenticated GET version, 200 to access/domains.
    fake_api({**EXAMPLE_API, "version": ApiError(401, "token rejected")})
    [r] = check_step("host", EXAMPLE_RAW, None, FakeRunner(), KNOWN)
    assert (r.key, r.status) == ("providers.proxmox.endpoint", "pass")


def test_host_calls_without_token(fake_api):
    check_step("host", EXAMPLE_RAW, TOKEN, FakeRunner(), KNOWN)
    assert fake_api.calls == [("https://pve.example.net:8006/", None, False)]


def test_host_certificate_error_points_at_insecure(fake_api):
    cert = ApiError(
        0, "certificate not trusted, set insecure: true if the host uses a self-signed certificate"
    )
    fake_api({**EXAMPLE_API, "access/domains": cert})
    [r] = check_step("host", EXAMPLE_RAW, None, FakeRunner(), KNOWN)
    assert (r.key, r.status, r.message) == ("providers.proxmox.insecure", "fail", cert.message)


def test_host_unreachable_points_at_endpoint(fake_api):
    fake_api(
        {
            **EXAMPLE_API,
            "access/domains": ApiError(0, "https://pve.example.net:8006 does not answer"),
        }
    )
    [r] = check_step("host", EXAMPLE_RAW, None, FakeRunner(), KNOWN)
    assert (r.key, r.status) == ("providers.proxmox.endpoint", "fail")
    assert "does not answer" in r.message


def test_host_answer_that_is_not_a_realm_list_fails(fake_api):
    message = (
        "https://pve.example.net:8006/ answered without a realm list, "
        "is it the Proxmox API on port 8006?"
    )
    for answer in ({"realm": "pam"}, "pam", None):
        fake_api({**EXAMPLE_API, "access/domains": answer})
        r = check_step("host", EXAMPLE_RAW, None, FakeRunner(), KNOWN)
        assert r == [CheckResult("providers.proxmox.endpoint", "fail", message)]


def test_token_answer_without_version_fails(fake_api):
    message = (
        "https://pve.example.net:8006/ answered without a version, "
        "is it the Proxmox API on port 8006?"
    )
    for answer in ({"release": "9.2"}, ["9.2.2"], None):
        fake_api({**EXAMPLE_API, "version": answer})
        r = check_step("token", EXAMPLE_RAW, TOKEN, FakeRunner(), KNOWN)
        assert r == [CheckResult("providers.proxmox.endpoint", "fail", message)]


def test_token_missing_names_the_variable(fake_api):
    [r] = check_step("token", EXAMPLE_RAW, None, FakeRunner(), KNOWN)
    assert (r.status, r.key) == ("fail", "providers.proxmox.api_token_env")
    assert "PROXMOX_VE_API_TOKEN" in r.message


def test_token_passes(fake_api):
    [r] = check_step("token", EXAMPLE_RAW, TOKEN, FakeRunner(), KNOWN)
    assert r == CheckResult(
        "providers.proxmox.api_token_env", "pass", "token may manage VMs on Proxmox VE 9.2.2"
    )
    assert fake_api.calls[-1] == ("https://pve.example.net:8006/", TOKEN, False)


def test_token_rejected(fake_api):
    fake_api(EXAMPLE_API, token_ok=False)
    [r] = check_step("token", EXAMPLE_RAW, TOKEN, FakeRunner(), KNOWN)
    assert (r.key, r.status) == ("providers.proxmox.api_token_env", "fail")
    assert r.message == "token rejected, check user, token id and secret"
    assert TOKEN not in r.message


def test_token_without_privileges_fails_with_separation_hint(fake_api):
    fake_api({**EXAMPLE_API, "access/permissions": {}})
    [r] = check_step("token", EXAMPLE_RAW, TOKEN, FakeRunner(), KNOWN)
    assert r.status == "fail"
    assert "privilege separation" in r.message


def test_guest_agent_privilege_has_a_pve_8_alternative():
    # PVE 9 replaced VM.Monitor with VM.GuestAgent.Audit; either one is enough.
    assert GUEST_AGENT_PRIVILEGES == {"VM.GuestAgent.Audit", "VM.Monitor"}
    assert not GUEST_AGENT_PRIVILEGES & REQUIRED_PRIVILEGES


def token_with(fake_api, privileges):
    fake_api({**EXAMPLE_API, "access/permissions": {"/": dict.fromkeys(privileges, 1)}})
    [r] = check_step("token", EXAMPLE_RAW, TOKEN, FakeRunner(), KNOWN)
    return r


def test_pve_9_token_with_guest_agent_audit_passes(fake_api):
    r = token_with(fake_api, [*REQUIRED_PRIVILEGES, "VM.GuestAgent.Audit"])
    assert (r.key, r.status) == ("providers.proxmox.api_token_env", "pass")


def test_pve_8_token_with_vm_monitor_passes(fake_api):
    r = token_with(fake_api, [*REQUIRED_PRIVILEGES, "VM.Monitor"])
    assert (r.key, r.status) == ("providers.proxmox.api_token_env", "pass")


def test_token_without_a_guest_agent_privilege_fails(fake_api):
    r = token_with(fake_api, REQUIRED_PRIVILEGES)
    assert (r.status, r.message) == (
        "fail",
        "token lacks VM.GuestAgent.Audit (or VM.Monitor on Proxmox VE 8)",
    )


def test_token_missing_privilege_is_named(fake_api):
    root = dict(EXAMPLE_API["access/permissions"]["/"])
    del root["VM.Clone"], root["SDN.Use"]
    fake_api({**EXAMPLE_API, "access/permissions": {"/": root}})
    [r] = check_step("token", EXAMPLE_RAW, TOKEN, FakeRunner(), KNOWN)
    assert (r.status, r.message) == ("fail", "token lacks SDN.Use, VM.Clone")


def test_ssh_runs_true_on_jump_host(fake_api, tmp_path):
    r = FakeRunner()
    results = check_step("ssh", raw_with_key(tmp_path), TOKEN, r, KNOWN)
    argv = r.calls[0][0]
    assert argv[0] == "ssh" and argv[-2:] == ["root@pve.example.net", "true"]
    assert "-i" in argv and results[-1].status == "pass"
    assert results[-1].key == "providers.proxmox.jump_host"


def test_ssh_passes_the_port(fake_api, tmp_path):
    r = FakeRunner()
    check_step("ssh", raw_with_key(tmp_path, "root@pve.example.net:2222"), TOKEN, r, KNOWN)
    argv = r.calls[0][0]
    assert argv[-4:] == ["-p", "2222", "root@pve.example.net", "true"]


def test_ssh_failure_suggests_ssh_copy_id(fake_api, tmp_path):
    raw = raw_with_key(tmp_path)
    [r] = check_step("ssh", raw, TOKEN, FakeRunner(fail_on="ssh"), KNOWN)
    assert (r.key, r.status) == ("providers.proxmox.jump_host", "fail")
    pub = f"{raw['ssh_private_key']}.pub"
    assert r.message == (
        f"ssh as root@pve.example.net failed, run ssh-copy-id -i {pub} root@pve.example.net"
    )


def test_ssh_missing_key_suggests_keygen(fake_api, tmp_path):
    raw = copy.deepcopy(EXAMPLE_RAW)
    key = tmp_path / "absent"
    raw["ssh_private_key"] = str(key)
    runner = FakeRunner()
    [r] = check_step("ssh", raw, TOKEN, runner, KNOWN)
    assert (r.key, r.status) == ("ssh_private_key", "fail")
    assert r.message == f"{key} not found, run ssh-keygen -t ed25519 -f {key}"
    assert runner.calls == []


def test_ssh_key_expands_against_host_home(fake_api, tmp_path, monkeypatch):
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "id_ed25519").write_text("not a real key\n")
    monkeypatch.setenv("OLAB_HOST_HOME", str(tmp_path))
    r = FakeRunner()
    check_step("ssh", EXAMPLE_RAW, TOKEN, r, KNOWN)
    argv = r.calls[0][0]
    assert argv[argv.index("-i") + 1] == str(tmp_path / ".ssh" / "id_ed25519")


OPTION = "-oProxyCommand=touch olab-pwned"


@pytest.mark.parametrize("step", ["ssh", "node", "networks"])
def test_jump_host_that_is_an_ssh_option_fails_without_ssh(fake_api, tmp_path, step):
    r = FakeRunner()
    results = check_step(step, raw_with_key(tmp_path, OPTION), TOKEN, r, KNOWN)
    assert CheckResult(f"{PVE}.jump_host", "fail", f"{OPTION} is not a host name") in results
    assert [a for a, _, _ in r.calls if a[0] == "ssh"] == []


def test_node_address_that_is_an_ssh_option_fails_without_ssh(fake_api, tmp_path):
    network = copy.deepcopy(EXAMPLE_API["nodes/pve/network"])
    network[0]["cidr"] = "-oProxyCommand=true/24"
    fake_api({**EXAMPLE_API, "nodes/pve/network": network})
    r = FakeRunner()
    results = check_step("node", raw_with_key(tmp_path), TOKEN, r, KNOWN)
    expected = CheckResult(f"{PVE}.jump_host", "fail", "-oProxyCommand=true is not a host name")
    assert expected in results
    assert [a for a, _, _ in r.calls if a[0] == "ssh"] == []


def test_node_address_prefers_the_interface_with_a_gateway(fake_api, tmp_path):
    lab = {"iface": "vmbr1", "type": "bridge", "cidr": "192.0.2.193/26"}
    network = [lab, *EXAMPLE_API["nodes/pve/network"][:1]]
    fake_api({**EXAMPLE_API, "nodes/pve/network": network})
    r = FakeRunner()
    check_step("node", raw_with_key(tmp_path), TOKEN, r, KNOWN)
    targets = [a[-2] for a, _, _ in r.calls if a[0] == "ssh"]
    assert targets == ["root@192.0.2.10"]


def test_check_step_never_raises_on_missing_keys(fake_api):
    for step in STEPS:
        for r in check_step(step, {}, None, FakeRunner(), KNOWN):
            assert r.status == "fail"


def test_save_returns_nothing(fake_api):
    assert check_step("save", EXAMPLE_RAW, TOKEN, FakeRunner(), KNOWN) == []


def test_failed_keeps_only_failures():
    ok = CheckResult("a", "pass", "fine")
    warn = CheckResult("b", "warn", "hm")
    bad = CheckResult("c", "fail", "no")
    assert failed([ok, warn, bad]) == [bad]


PVE = "providers.proxmox"


def by_key(results):
    return {r.key: r for r in results}


def ssh_targets(runner):
    """The (target, remote command) of each ssh call."""
    return [(a[-2], a[-1]) for a, _, _ in runner.calls if a[0] == "ssh"]


def test_node_storage_and_snippets_pass(fake_api, tmp_path):
    results = check_step("node", raw_with_key(tmp_path), TOKEN, FakeRunner(), KNOWN)
    assert failed(results) == []
    got = by_key(results)
    assert got[f"{PVE}.node"].status == "pass"
    assert got[f"{PVE}.storage"].message == "500 GiB free"
    assert got[f"{PVE}.snippets_datastore"].status == "pass"
    assert got[f"{PVE}.jump_host"].status == "pass"


def test_node_unknown_fails(fake_api, tmp_path):
    raw = raw_with_key(tmp_path)
    raw["providers"]["proxmox"]["node"] = "pve2"
    [r] = check_step("node", raw, TOKEN, FakeRunner(), KNOWN)
    assert (r.key, r.status) == (f"{PVE}.node", "fail")
    assert "pve2" in r.message and "pve" in r.message


def test_storage_without_images_fails(fake_api, tmp_path):
    storage = copy.deepcopy(EXAMPLE_API["nodes/pve/storage"])
    storage[0]["content"] = "rootdir"
    fake_api({**EXAMPLE_API, "nodes/pve/storage": storage})
    results = check_step("node", raw_with_key(tmp_path), TOKEN, FakeRunner(), KNOWN)
    r = by_key(results)[f"{PVE}.storage"]
    assert r.status == "fail"
    assert "local-lvm" in r.message and "images" in r.message


def test_snippets_not_enabled_names_the_ui_path(fake_api, tmp_path):
    storage = copy.deepcopy(EXAMPLE_API["nodes/pve/storage"])
    storage[1]["content"] = "iso,vztmpl"
    fake_api({**EXAMPLE_API, "nodes/pve/storage": storage})
    results = check_step("node", raw_with_key(tmp_path), TOKEN, FakeRunner(), KNOWN)
    assert by_key(results)[f"{PVE}.snippets_datastore"] == CheckResult(
        f"{PVE}.snippets_datastore",
        "fail",
        "enable Snippets on local: Datacenter → Storage → local → Content",
    )


def test_node_address_ssh_runs_against_bridge_address(fake_api, tmp_path):
    r = FakeRunner()
    check_step("node", raw_with_key(tmp_path), TOKEN, r, KNOWN)
    assert ssh_targets(r) == [("root@192.0.2.10", "true")]
    failing = FakeRunner(fail_on="ssh")
    results = check_step("node", raw_with_key(tmp_path), TOKEN, failing, KNOWN)
    assert by_key(results)[f"{PVE}.jump_host"] == CheckResult(
        f"{PVE}.jump_host",
        "fail",
        "ssh to the node address 192.0.2.10 failed; the provider uploads snippets there",
    )


def test_networks_pass(fake_api, tmp_path):
    results = check_step("networks", raw_with_key(tmp_path), TOKEN, FakeRunner(), KNOWN)
    assert failed(results) == []
    assert [r for r in results if r.status == "warn"] == []


def test_networks_bridge_missing_fails(fake_api, tmp_path):
    raw = raw_with_key(tmp_path)
    raw["providers"]["proxmox"]["mgmt"]["bridge"] = "vmbr9"
    results = check_step("networks", raw, TOKEN, FakeRunner(), KNOWN)
    r = by_key(results)[f"{PVE}.mgmt.bridge"]
    assert r.status == "fail" and "vmbr9" in r.message


def internal_bridge(fake_api, tmp_path, **fields):
    """Run the networks step with vmbr1 carrying only `fields` besides its name and type."""
    network = copy.deepcopy(EXAMPLE_API["nodes/pve/network"])
    network[1] = {"iface": "vmbr1", "type": "bridge", **fields}
    fake_api({**EXAMPLE_API, "nodes/pve/network": network})
    results = check_step("networks", raw_with_key(tmp_path), TOKEN, FakeRunner(), KNOWN)
    return by_key(results)[f"{PVE}.internal.bridge"]


def test_networks_internal_bridge_vlan_aware_passes(fake_api, tmp_path):
    r = internal_bridge(fake_api, tmp_path, bridge_vlan_aware=1)
    assert r == CheckResult(f"{PVE}.internal.bridge", "pass", "bridge vmbr1 found")


def test_networks_internal_bridge_with_a_physical_port_passes(fake_api, tmp_path):
    # olab prepare accepts a bridge with a port: the lab VLANs then leave on that NIC.
    r = internal_bridge(fake_api, tmp_path, bridge_ports="eno2")
    assert r == CheckResult(f"{PVE}.internal.bridge", "pass", "bridge vmbr1 found")


def test_networks_internal_bridge_neither_vlan_aware_nor_ported_fails(fake_api, tmp_path):
    for fields in ({}, {"bridge_ports": ""}, {"bridge_vlan_aware": 0}):
        r = internal_bridge(fake_api, tmp_path, **fields)
        assert r == CheckResult(
            f"{PVE}.internal.bridge",
            "fail",
            "bridge vmbr1 must be VLAN-aware or have a physical port",
        )


def test_networks_range_outside_cidr_matches_load_config_message(fake_api, tmp_path):
    raw = raw_with_key(tmp_path)
    raw["providers"]["proxmox"]["mgmt"]["range"] = "198.51.100.100-198.51.100.199"
    results = check_step("networks", raw, TOKEN, FakeRunner(), KNOWN)
    assert (
        CheckResult(
            f"{PVE}.mgmt.range",
            "fail",
            "range 198.51.100.100-198.51.100.199 is outside 192.0.2.0/24",
        )
        in results
    )


def test_networks_internal_overlapping_mgmt_fails(fake_api, tmp_path):
    raw = raw_with_key(tmp_path)
    raw["providers"]["proxmox"]["internal"]["cidr"] = "192.0.2.0/24"
    results = check_step("networks", raw, TOKEN, FakeRunner(), KNOWN)
    r = by_key(results)[f"{PVE}.internal.cidr"]
    assert r.status == "fail" and "overlaps mgmt 192.0.2.0/24" in r.message


def test_networks_never_raises_on_bad_values(fake_api, tmp_path):
    raw = raw_with_key(tmp_path)
    raw["providers"]["proxmox"]["mgmt"]["range"] = "192.0.2.100"
    raw["providers"]["proxmox"]["internal"]["vlan_range"] = "many"
    results = check_step("networks", raw, TOKEN, FakeRunner(), KNOWN)
    # A range without a dash is no ConfigError, so it fails on the mgmt block.
    assert {r.key for r in failed(results)} == {f"{PVE}.mgmt", f"{PVE}.internal.vlan_range"}


def test_networks_gateway_ping_failure_is_a_warning(fake_api, tmp_path):
    results = check_step(
        "networks", raw_with_key(tmp_path), TOKEN, FakeRunner(fail_on="ssh"), KNOWN
    )
    assert failed(results) == []
    r = by_key(results)[f"{PVE}.mgmt.gateway"]
    assert r.status == "warn" and "192.0.2.1" in r.message


def write_allocation(state, name, mgmt):
    path = state / "deployments" / name / "allocation.json"
    path.parent.mkdir(parents=True)
    nodes = [
        {"key": f"n{i}", "hostname": f"n{i}", "component": "n", "index": i, "mgmt": a,
         "internal": {}, "vm_id": 7000 + i}
        for i, a in enumerate(mgmt)
    ]  # fmt: skip
    path.write_text(
        json.dumps({"provider": "proxmox", "deployment": name, "networks": {}, "nodes": nodes})
    )


def test_networks_sweep_skips_allocated_addresses(fake_api, tmp_path, monkeypatch):
    state = tmp_path / "state"
    write_allocation(state, "lab", ["192.0.2.100", "192.0.2.101"])
    monkeypatch.setenv("OLAB_STATE_DIR", str(state))
    r = FakeRunner(stdout={"ssh": "192.0.2.150\n192.0.2.120\n"})
    results = check_step("networks", raw_with_key(tmp_path), TOKEN, r, KNOWN)
    [sweep] = [cmd for _, cmd in ssh_targets(r) if cmd.startswith("for a in")]
    swept = sweep.split("; do")[0].split()[3:]
    assert swept[0] == "192.0.2.102" and swept[-1] == "192.0.2.199" and len(swept) == 98
    assert sweep.endswith("; do ping -c 1 -W 1 $a >/dev/null 2>&1 && echo $a & done; wait")
    assert by_key(results)[f"{PVE}.mgmt.range"] == CheckResult(
        f"{PVE}.mgmt.range", "warn", "addresses in the range answer ping: 192.0.2.120, 192.0.2.150"
    )


def test_networks_sweep_cap(fake_api, tmp_path):
    raw = raw_with_key(tmp_path)
    pve = raw["providers"]["proxmox"]
    pve["mgmt"].update(
        cidr="198.18.0.0/16", gateway="198.18.0.1", dns=["198.18.0.1"],
        range="198.18.0.2-198.18.1.2",
    )  # fmt: skip
    pve["internal"]["cidr"] = "198.51.100.0/24"
    r = FakeRunner()
    results = check_step("networks", raw, TOKEN, r, KNOWN)
    assert by_key(results)[f"{PVE}.mgmt.range"] == CheckResult(
        f"{PVE}.mgmt.range", "warn", "range too large to sweep"
    )
    assert not [c for _, c in ssh_targets(r) if c.startswith("for a in")]


def test_vm_ids_warn_lists_used_ids_without_template(fake_api, tmp_path):
    resources = [{"type": "qemu", "vmid": i, "node": "pve"} for i in range(7000, 7007)]
    resources.append({"type": "qemu", "vmid": 6999, "node": "pve"})
    fake_api({**EXAMPLE_API, "cluster/resources": resources})
    raw = raw_with_key(tmp_path)
    raw["providers"]["proxmox"]["template_vm_id"] = 7000
    results = check_step("vm_ids", raw, TOKEN, FakeRunner(), KNOWN)
    assert by_key(results)[f"{PVE}.vm_id_range"] == CheckResult(
        f"{PVE}.vm_id_range",
        "warn",
        "6 VMs already use ids in the range: 7001, 7002, 7003, 7004, 7005",
    )
    # The template has its own check in the gate; this step must not need olab prepare.
    assert f"{PVE}.template_vm_id" not in by_key(results)


def test_vm_ids_bad_range_matches_load_config_message(fake_api, tmp_path):
    raw = raw_with_key(tmp_path)
    raw["providers"]["proxmox"]["vm_id_range"] = "7999-7000"
    assert check_step("vm_ids", raw, TOKEN, FakeRunner(), KNOWN) == [
        CheckResult(f"{PVE}.vm_id_range", "fail", "start 7999 is greater than end 7000")
    ]


def test_choices_node_and_networks(fake_api):
    assert choices("node", EXAMPLE_RAW, TOKEN) == {
        "nodes": ["pve"],
        "storages": [
            {"name": "local-lvm", "content": ["images", "rootdir"], "avail_gib": 500},
            {"name": "local", "content": ["snippets", "iso", "vztmpl"], "avail_gib": 50},
        ],
    }
    assert choices("networks", EXAMPLE_RAW, TOKEN) == {
        "bridges": [
            {"name": "vmbr0", "vlan_aware": False, "cidr": "192.0.2.10/24",
             "gateway": "192.0.2.1"},
            {"name": "vmbr1", "vlan_aware": True, "cidr": None, "gateway": None},
        ],
        "suggested": {"cidr": "192.0.2.0/24", "gateway": "192.0.2.1", "dns": ["192.0.2.1"]},
    }  # fmt: skip
    assert choices("host", EXAMPLE_RAW, TOKEN) == {}


def test_choices_never_raises(fake_api):
    fake_api({**EXAMPLE_API, "nodes": ApiError(401, "token rejected")})
    assert choices("node", EXAMPLE_RAW, None) == {}
    assert choices("networks", {}, None) == {}


def gate_config(tmp_path, monkeypatch, outside=None):
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", TOKEN)
    raw = raw_with_key(tmp_path)
    if outside:
        raw["providers"]["proxmox"]["outside"] = outside
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(raw))
    return load_config(path)


# jump_host carries two results: the jump host ssh and the node address ssh.
GATE_KEYS = {
    f"{PVE}.endpoint",
    f"{PVE}.api_token_env",
    f"{PVE}.jump_host",
    f"{PVE}.node",
    f"{PVE}.storage",
    f"{PVE}.snippets_datastore",
    f"{PVE}.mgmt.bridge",
    f"{PVE}.internal.bridge",
    f"{PVE}.template_vm_id",
}


def test_gate_runs_deterministic_set_only(fake_api, tmp_path, monkeypatch):
    cfg = gate_config(tmp_path, monkeypatch)
    r = FakeRunner()
    results = gate(cfg, cfg.provider("proxmox"), r, KNOWN)
    assert {x.key for x in results} == GATE_KEYS
    assert all(x.status == "pass" for x in results)
    assert ssh_targets(r) == [("root@pve.example.net", "true"), ("root@192.0.2.10", "true")]
    assert [x.key for x in results].count(f"{PVE}.jump_host") == 2
    assert all(TOKEN not in x.message for x in results)


def test_gate_checks_the_outside_bridge(fake_api, tmp_path, monkeypatch):
    # The example config names vmbr2 for the outside network; the example host has no vmbr2.
    cfg = gate_config(tmp_path, monkeypatch, outside={"bridge": "vmbr2", "vlan": 20})
    results = gate(cfg, cfg.provider("proxmox"), FakeRunner(), KNOWN)
    assert failed(results) == [
        CheckResult(f"{PVE}.outside.bridge", "fail", "bridge vmbr2 not found on pve")
    ]
    network = [*EXAMPLE_API["nodes/pve/network"], {"iface": "vmbr2", "type": "bridge"}]
    fake_api({**EXAMPLE_API, "nodes/pve/network": network})
    results = gate(cfg, cfg.provider("proxmox"), FakeRunner(), KNOWN)
    assert {x.key for x in results} == GATE_KEYS | {f"{PVE}.outside.bridge"}
    assert failed(results) == []


def test_gate_template_not_a_template_fails(fake_api, tmp_path, monkeypatch):
    cfg = gate_config(tmp_path, monkeypatch)
    fake_api({**EXAMPLE_API, "nodes/pve/qemu/9100/config": {"template": 0}})
    results = gate(cfg, cfg.provider("proxmox"), FakeRunner(), KNOWN)
    assert [(x.key, x.status) for x in failed(results)] == [(f"{PVE}.template_vm_id", "fail")]
    fake_api({k: v for k, v in EXAMPLE_API.items() if k != "nodes/pve/qemu/9100/config"})
    results = gate(cfg, cfg.provider("proxmox"), FakeRunner(), KNOWN)
    assert failed(results) == [
        CheckResult(
            f"{PVE}.template_vm_id", "fail", "template VM 9100 not found on pve, run olab prepare"
        )
    ]


def odd_answers():
    """API answers of an unexpected shape, as a broken proxy or a future PVE might send."""
    yield {**EXAMPLE_API, "nodes": None}
    yield {**EXAMPLE_API, "nodes/pve/network": None}
    yield {**EXAMPLE_API, "nodes/pve/network": [None]}
    yield {**EXAMPLE_API, "nodes/pve/network": [{"iface": "vmbr0", "type": "bridge", "cidr": 5}]}
    storage = copy.deepcopy(EXAMPLE_API["nodes/pve/storage"])
    storage[0]["avail"] = None
    yield {**EXAMPLE_API, "nodes/pve/storage": storage}
    yield {**EXAMPLE_API, "cluster/resources": [{"vmid": "7001"}]}
    yield {**EXAMPLE_API, "cluster/resources": None}


def test_odd_api_answers_fail_instead_of_raising(fake_api, tmp_path):
    raw = raw_with_key(tmp_path)
    for answers in odd_answers():
        fake_api(answers)
        for step in STEPS:
            for r in check_step(step, raw, TOKEN, FakeRunner(), KNOWN):
                assert r.status in ("pass", "warn", "fail")
        for step in ("node", "networks"):
            assert isinstance(choices(step, raw, TOKEN), dict)


def test_null_nodes_and_network_fail(fake_api, tmp_path):
    raw = raw_with_key(tmp_path)
    fake_api({**EXAMPLE_API, "nodes": None})
    assert check_step("node", raw, TOKEN, FakeRunner(), KNOWN) == [
        CheckResult(f"{PVE}.node", "fail", "the Proxmox API answered in an unexpected shape")
    ]
    assert choices("node", raw, TOKEN) == {}
    fake_api({**EXAMPLE_API, "nodes/pve/network": None})
    node = by_key(check_step("node", raw, TOKEN, FakeRunner(), KNOWN))
    assert node[f"{PVE}.jump_host"].status == "fail"
    networks = by_key(check_step("networks", raw, TOKEN, FakeRunner(), KNOWN))
    assert networks[f"{PVE}.mgmt.bridge"].status == "fail"
    assert networks[f"{PVE}.internal.bridge"].status == "fail"
    assert choices("networks", raw, TOKEN) == {}


def test_key_and_steps_for():
    assert key("kvm", "mgmt.bridge") == "providers.kvm.mgmt.bridge"
    assert MGMT_BRIDGE == key("proxmox", "mgmt.bridge")
    assert steps_for("kvm") == ("host", "ssh", "pool", "networks", "image", "save")
    assert steps_for("proxmox") == STEPS and steps_for("nope") == ()
    assert steps_for("compose") == ("save",)


def test_steps_for_vmware():
    assert (
        steps_for("vmware")
        == STEPS_VMWARE
        == (
            "host",
            "secret",
            "ssh",
            "placement",
            "networks",
            "template",
            "save",
        )
    )


def test_provider_of():
    assert (
        provider_of({"default_provider": "kvm", "providers": {"kvm": {}, "proxmox": {}}}) == "kvm"
    )
    assert provider_of({"providers": {"kvm": {}}}) == "kvm"
    assert provider_of({}) is None


KVM = "providers.kvm"
KVM_POOL_INFO = KVM_HOST["pool-info"]
LOGICAL_POOL = "<pool type='logical'><target><path>/dev/vg0</path></target></pool>"


def kvm_raw(tmp_path, **section):
    """The example config with KVM as the default provider and a key file in tmp_path."""
    raw = raw_with_key(tmp_path)
    raw["default_provider"] = "kvm"
    raw["providers"]["kvm"].update(section)
    return raw


def kvm_check(step, raw, overrides=None):
    runner = FakeRunner(stdout={"ssh": kvm_host(overrides)})
    return check_step(step, raw, None, runner, KNOWN), runner


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_host_step_tcp_refused_fails(tmp_path):
    port = closed_port()
    raw = kvm_raw(tmp_path, jump_host=f"root@127.0.0.1:{port}")
    [r] = check_step("host", raw, None, FakeRunner(), KNOWN)
    assert (r.key, r.status) == (f"{KVM}.jump_host", "fail")
    assert r.message.startswith(f"127.0.0.1:{port} does not answer: ")


def test_host_step_open_port_passes(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        raw = kvm_raw(tmp_path, jump_host=f"root@127.0.0.1:{s.getsockname()[1]}")
        r = check_step("host", raw, None, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{KVM}.jump_host", "pass", "ssh port answers")]


def test_host_step_defaults_to_port_22(tmp_path, monkeypatch):
    seen = []

    def connect(address, timeout):
        seen.append((address, timeout))
        return socket.socket()

    monkeypatch.setattr(socket, "create_connection", connect)
    [r] = check_step("host", kvm_raw(tmp_path), None, FakeRunner(), KNOWN)
    assert seen == [(("kvm.example.net", 22), 5)]
    assert r.status == "pass"


def test_host_step_missing_jump_host_fails(tmp_path):
    raw = kvm_raw(tmp_path)
    del raw["providers"]["kvm"]["jump_host"]
    assert check_step("host", raw, None, FakeRunner(), KNOWN) == [
        CheckResult(f"{KVM}.jump_host", "fail", "missing")
    ]


def test_ssh_kvm_passes(tmp_path):
    results, runner = kvm_check("ssh", kvm_raw(tmp_path))
    assert [(r.key, r.status) for r in results] == [
        (f"{KVM}.jump_host", "pass"),
        (f"{KVM}.jump_host", "pass"),
        (f"{KVM}.jump_host", "pass"),
        (f"{KVM}.uri", "pass"),
    ]
    assert results[0].message == "ssh as root@kvm.example.net works"
    assert results[2].message == "/dev/kvm present"
    assert runner.ssh_commands() == [
        "true",
        "virsh --connect qemu:///system version",
        "test -e /dev/kvm",
    ]


def test_ssh_without_virsh_fails_with_install_hint(tmp_path):
    results, _ = kvm_check("ssh", kvm_raw(tmp_path), {"version": RunError})
    hint = (
        "virsh failed on the host, install libvirt "
        "(libvirt-clients and libvirt-daemon-system on Debian and Ubuntu)"
    )
    assert CheckResult(f"{KVM}.jump_host", "fail", hint) in results


NO_KVM = "no /dev/kvm on the host, enable virtualization in the firmware or nested virtualization"


def test_ssh_dev_kvm_missing_fails(tmp_path):
    results, _ = kvm_check("ssh", kvm_raw(tmp_path), {"/dev/kvm": RunError})
    assert failed(results) == [CheckResult(f"{KVM}.jump_host", "fail", NO_KVM)]


def test_ssh_kvm_session_uri_connects_to_the_session(tmp_path):
    raw = kvm_raw(tmp_path, uri="qemu+ssh://root@kvm.example.net/session")
    results, runner = kvm_check("ssh", raw)
    assert not failed(results)
    assert runner.ssh_commands()[1] == "virsh --connect qemu:///session version"


@pytest.mark.parametrize("uri", ["qemu+ssh://root@kvm.example.net/system", "qemu:///system"])
def test_ssh_kvm_uri_prefixes_pass(tmp_path, uri):
    results, _ = kvm_check("ssh", kvm_raw(tmp_path, uri=uri))
    assert by_key(results)[f"{KVM}.uri"].status == "pass"


def test_ssh_kvm_uri_other_scheme_fails(tmp_path):
    results, _ = kvm_check("ssh", kvm_raw(tmp_path, uri="xen+ssh://root@kvm.example.net/"))
    expected = CheckResult(f"{KVM}.uri", "fail", "uri must start with qemu+ssh:// or qemu:///")
    assert expected in results


def test_ssh_kvm_missing_uri_still_checks_the_host(tmp_path):
    raw = kvm_raw(tmp_path)
    del raw["providers"]["kvm"]["uri"]
    results, runner = kvm_check("ssh", raw)
    assert CheckResult(f"{KVM}.uri", "fail", "missing") in results
    assert len(runner.ssh_commands()) == 3


def test_ssh_kvm_jump_failure_short_circuits(tmp_path):
    raw = kvm_raw(tmp_path)
    runner = FakeRunner(fail_on="ssh")
    [r] = check_step("ssh", raw, None, runner, KNOWN)
    assert (r.key, r.status) == (f"{KVM}.jump_host", "fail")
    assert r.message.startswith("ssh as root@kvm.example.net failed, run ssh-copy-id")
    assert len(runner.calls) == 1


def test_ssh_kvm_option_host_fails_without_ssh(tmp_path):
    runner = FakeRunner()
    results = check_step("ssh", kvm_raw(tmp_path, jump_host=OPTION), None, runner, KNOWN)
    assert CheckResult(f"{KVM}.jump_host", "fail", f"{OPTION} is not a host name") in results
    assert runner.calls == []


def test_pool_passes_with_free_space(tmp_path):
    results, runner = kvm_check("pool", kvm_raw(tmp_path))
    assert results == [CheckResult(f"{KVM}.storage_pool", "pass", "900.00 GiB free")]
    assert runner.ssh_commands() == [
        "virsh --connect qemu:///system pool-dumpxml default",
        "virsh --connect qemu:///system pool-list --name",
        "virsh --connect qemu:///system pool-info default",
    ]


def test_pool_name_with_shell_characters_is_one_quoted_argument(tmp_path):
    name = "a b; touch /tmp/x"
    raw = kvm_raw(tmp_path, storage_pool=name)
    results, runner = kvm_check("pool", raw, {"pool-list --name": f"{name}\n"})
    assert results == [CheckResult(f"{KVM}.storage_pool", "pass", "900.00 GiB free")]
    assert runner.ssh_commands() == [
        "virsh --connect qemu:///system pool-dumpxml 'a b; touch /tmp/x'",
        "virsh --connect qemu:///system pool-list --name",
        "virsh --connect qemu:///system pool-info 'a b; touch /tmp/x'",
    ]
    argv = runner.calls[0][0]
    assert argv[-1] == "virsh --connect qemu:///system pool-dumpxml 'a b; touch /tmp/x'"


def test_pool_not_found_names_the_pools(tmp_path):
    raw = kvm_raw(tmp_path, storage_pool="olab")
    results, _ = kvm_check("pool", raw, {"pool-dumpxml": RunError})
    hint = "pool olab not found, the host has default"
    assert results == [CheckResult(f"{KVM}.storage_pool", "fail", hint)]


def test_pool_not_a_dir_pool_fails(tmp_path):
    results, _ = kvm_check("pool", kvm_raw(tmp_path), {"pool-dumpxml": LOGICAL_POOL})
    hint = (
        "pool default is type 'logical' with path /dev/vg0, "
        "a dir, fs or netfs pool with a target path is required"
    )
    assert results == [CheckResult(f"{KVM}.storage_pool", "fail", hint)]


def test_pool_without_xml_fails(tmp_path):
    results, _ = kvm_check("pool", kvm_raw(tmp_path), {"pool-dumpxml": "error"})
    hint = "virsh pool-dumpxml default returned no pool XML"
    assert results == [CheckResult(f"{KVM}.storage_pool", "fail", hint)]


def test_pool_inactive_fails(tmp_path):
    results, _ = kvm_check("pool", kvm_raw(tmp_path), {"pool-list --name": "olab\n"})
    hint = "pool default is not active, run virsh pool-start default"
    assert results == [CheckResult(f"{KVM}.storage_pool", "fail", hint)]


def test_pool_without_autostart_warns(tmp_path):
    info = KVM_POOL_INFO.replace("Autostart:      yes", "Autostart:      no")
    results, _ = kvm_check("pool", kvm_raw(tmp_path), {"pool-info": info})
    hint = "pool default does not autostart, run virsh pool-autostart default"
    assert results == [
        CheckResult(f"{KVM}.storage_pool", "warn", hint),
        CheckResult(f"{KVM}.storage_pool", "pass", "900.00 GiB free"),
    ]


def test_pool_inactive_ignores_the_pool_info_state(tmp_path):
    info = KVM_POOL_INFO.replace("running", "inactive")
    results, _ = kvm_check("pool", kvm_raw(tmp_path), {"pool-info": info})
    assert results == [CheckResult(f"{KVM}.storage_pool", "pass", "900.00 GiB free")]


def test_pool_active_list_failure_fails(tmp_path):
    results, _ = kvm_check("pool", kvm_raw(tmp_path), {"pool-list --name": RunError})
    hint = "virsh pool-list failed on the host"
    assert results == [CheckResult(f"{KVM}.storage_pool", "fail", hint)]


# virsh pool-info under a German locale.
TRANSLATED_POOL_INFO = (
    "Name:           default\n"
    "Zustand:        laufend\n"
    "Automatischer Start: nein\n"
    "Verfügbar:      900,00 GiB\n"
)


@pytest.mark.parametrize("info", [RunError, "garbage", TRANSLATED_POOL_INFO])
def test_pool_info_unreadable_still_passes(tmp_path, info):
    results, _ = kvm_check("pool", kvm_raw(tmp_path), {"pool-info": info})
    assert results == [CheckResult(f"{KVM}.storage_pool", "pass", "pool default is active")]


def test_pool_missing_keys_fail(tmp_path):
    raw = kvm_raw(tmp_path)
    del raw["providers"]["kvm"]["storage_pool"]
    results, runner = kvm_check("pool", raw)
    assert results == [CheckResult(f"{KVM}.storage_pool", "fail", "missing")]
    assert runner.calls == []


def test_pool_choices_lists_names(tmp_path):
    runner = FakeRunner(stdout={"ssh": kvm_host({"pool-list": "default\nolab\n"})})
    found = choices("pool", kvm_raw(tmp_path), None, runner, KNOWN)
    assert found == {"pools": ["default", "olab"]}
    assert runner.ssh_commands() == ["virsh --connect qemu:///system pool-list --all --name"]


def test_pool_choices_on_ssh_failure_is_empty(tmp_path):
    runner = FakeRunner(stdout={"ssh": kvm_host({"pool-list": RunError})})
    assert choices("pool", kvm_raw(tmp_path), None, runner, KNOWN) == {}


def test_kvm_steps_never_raise_on_missing_keys():
    raw = {"default_provider": "kvm", "providers": {"kvm": {}}}
    for step in steps_for("kvm"):
        for r in check_step(step, raw, None, FakeRunner(), KNOWN):
            assert r.status == "fail"


NETWORK_MGMT = {
    "network": "olab-mgmt",
    "cidr": "198.51.100.0/24",
    "gateway": "198.51.100.1",
    "dns": ["198.51.100.1"],
    "range": "198.51.100.100-198.51.100.199",
}
LIST_BRIDGES = "ip -j link show type bridge"
LIST_NETWORKS = "virsh --connect qemu:///system net-list --all --name"
LIST_ACTIVE = "virsh --connect qemu:///system net-list --name"


def test_networks_kvm_bridge_missing_fails(tmp_path):
    raw = kvm_raw(tmp_path)
    results, _ = kvm_check("networks", raw, {"link show": '[{"ifname":"virbr0"}]'})
    hint = "bridge br0 not found, the host has virbr0"
    assert CheckResult(f"{KVM}.mgmt.bridge", "fail", hint) in results


def test_networks_missing_mgmt_network_warns_before_prepare(tmp_path):
    raw = kvm_raw(tmp_path, mgmt=NETWORK_MGMT)
    results, runner = kvm_check("networks", raw, {"net-list": "default\n"})
    hint = "network olab-mgmt does not exist yet, olab prepare --provider kvm creates it as NAT"
    assert results == [CheckResult(f"{KVM}.mgmt.network", "warn", hint)]
    assert runner.ssh_commands() == [LIST_NETWORKS, LIST_ACTIVE]


def test_networks_missing_mgmt_network_still_checks_outside(tmp_path):
    raw = kvm_raw(tmp_path, mgmt=NETWORK_MGMT, outside={"bridge": "br9"})
    results, runner = kvm_check("networks", raw, {"net-list": "default\n"})
    hint = "network olab-mgmt does not exist yet, olab prepare --provider kvm creates it as NAT"
    assert results == [
        CheckResult(f"{KVM}.mgmt.network", "warn", hint),
        CheckResult(
            f"{KVM}.outside.bridge", "fail", "bridge br9 not found, the host has br0, virbr0"
        ),
    ]
    assert not [c for c in runner.ssh_commands() if "ping" in c]


def test_networks_kvm_existing_network_pings(tmp_path, monkeypatch):
    monkeypatch.setenv("OLAB_STATE_DIR", str(tmp_path / "state"))
    results, runner = kvm_check("networks", kvm_raw(tmp_path, mgmt=NETWORK_MGMT))
    assert results == [
        CheckResult(f"{KVM}.mgmt.network", "pass", "network olab-mgmt found"),
        CheckResult(f"{KVM}.mgmt.gateway", "pass", "gateway 198.51.100.1 answers ping"),
        CheckResult(f"{KVM}.mgmt.range", "pass", "no address in the range answers ping"),
    ]
    commands = runner.ssh_commands()
    assert commands[:3] == [LIST_NETWORKS, LIST_ACTIVE, "ping -c 1 -W 1 198.51.100.1"]
    assert commands[3].startswith("for a in 198.51.100.100 ")


def test_networks_kvm_bridge_and_network_both_set_fails(tmp_path):
    raw = kvm_raw(tmp_path)
    raw["providers"]["kvm"]["mgmt"]["network"] = "olab-mgmt"
    results, runner = kvm_check("networks", raw)
    assert results == [CheckResult(f"{KVM}.mgmt", "fail", "set exactly one of bridge or network")]
    assert runner.calls == []


def test_networks_kvm_ip_failure_asks_for_iproute2(tmp_path, monkeypatch):
    monkeypatch.setenv("OLAB_STATE_DIR", str(tmp_path / "state"))
    results, _ = kvm_check("networks", kvm_raw(tmp_path), {"link show": RunError})
    hint = "ip failed on the host, install iproute2"
    assert failed(results) == [CheckResult(f"{KVM}.mgmt.bridge", "fail", hint)]


def test_networks_kvm_listing_failure_without_ssh_fails_on_jump_host(tmp_path):
    results, _ = kvm_check("networks", kvm_raw(tmp_path), {"link show": RunError, "true": RunError})
    hint = "ssh to root@kvm.example.net failed while listing bridges"
    assert results == [CheckResult(f"{KVM}.jump_host", "fail", hint)]


def test_networks_kvm_network_only_lists_no_bridges(tmp_path, monkeypatch):
    monkeypatch.setenv("OLAB_STATE_DIR", str(tmp_path / "state"))
    raw = kvm_raw(tmp_path, mgmt=NETWORK_MGMT)
    results, runner = kvm_check("networks", raw, {"link show": RunError})
    assert not failed(results)
    assert LIST_BRIDGES not in runner.ssh_commands()


@pytest.mark.parametrize(
    ("section", "path", "name"),
    [
        ({"mgmt": NETWORK_MGMT}, "mgmt.network", "olab-mgmt"),
        ({"outside": {"network": "default"}}, "outside.network", "default"),
    ],
)
def test_networks_kvm_inactive_network_fails(tmp_path, monkeypatch, section, path, name):
    monkeypatch.setenv("OLAB_STATE_DIR", str(tmp_path / "state"))
    results, _ = kvm_check("networks", kvm_raw(tmp_path, **section), {"net-list --name": ""})
    hint = f"network {name} is not active, run virsh net-start {name}"
    assert CheckResult(f"{KVM}.{path}", "fail", hint) in results


def test_networks_kvm_outside_network_missing_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("OLAB_STATE_DIR", str(tmp_path / "state"))
    results, _ = kvm_check("networks", kvm_raw(tmp_path, outside={"network": "olab-out"}))
    hint = "network olab-out not found, the host has default, olab-mgmt"
    assert CheckResult(f"{KVM}.outside.network", "fail", hint) in results


def test_choices_networks_kvm_suggests_from_bridge(tmp_path):
    runner = FakeRunner(stdout={"ssh": kvm_host()})
    found = choices("networks", kvm_raw(tmp_path), None, runner, KNOWN)
    assert found == {
        "bridges": ["br0", "virbr0"],
        "networks": ["default", "olab-mgmt"],
        "suggested": {
            "cidr": "198.51.100.0/24",
            "gateway": "198.51.100.1",
            "dns": ["198.51.100.1"],
        },
    }
    assert runner.ssh_commands()[-2:] == [
        "ip -j addr show br0",
        "ip -j route show default dev br0",
    ]


def test_choices_networks_kvm_bridge_without_default_route_suggests_only_cidr(tmp_path):
    runner = FakeRunner(stdout={"ssh": kvm_host({"route show": "[]"})})
    found = choices("networks", kvm_raw(tmp_path), None, runner, KNOWN)
    assert found["suggested"] == {"cidr": "198.51.100.0/24"}


def test_choices_networks_kvm_suggests_from_network(tmp_path):
    runner = FakeRunner(stdout={"ssh": kvm_host()})
    found = choices("networks", kvm_raw(tmp_path, mgmt=NETWORK_MGMT), None, runner, KNOWN)
    assert found["suggested"] == {
        "cidr": "198.51.100.0/24",
        "gateway": "198.51.100.1",
        "dns": ["198.51.100.1"],
    }
    assert runner.ssh_commands()[-1] == "virsh --connect qemu:///system net-dumpxml olab-mgmt"


def test_choices_networks_kvm_on_ssh_failure_is_empty(tmp_path):
    runner = FakeRunner(stdout={"ssh": kvm_host({"net-list": RunError})})
    assert choices("networks", kvm_raw(tmp_path), None, runner, KNOWN) == {}


def test_image_present_passes(tmp_path):
    results, runner = kvm_check("image", kvm_raw(tmp_path))
    message = "base image olab-ubuntu-26.04-20260927 in pool default"
    assert results == [CheckResult(f"{KVM}.storage_pool", "pass", message)]
    assert runner.ssh_commands() == ["virsh --connect qemu:///system vol-list default"]
    found = find_image(kvm_raw(tmp_path), FakeRunner(stdout={"ssh": kvm_host()}), KNOWN, None)
    assert found == {"present": True, "message": message}


def test_image_missing_warns_before_prepare(tmp_path):
    empty = {"vol-list": " Name  Path\n----\n"}
    results, _ = kvm_check("image", kvm_raw(tmp_path), empty)
    hint = (
        "base image not in pool default yet, "
        "run olab prepare --provider kvm after Save, then Check image"
    )
    assert results == [CheckResult(f"{KVM}.storage_pool", "warn", hint)]
    runner = FakeRunner(stdout={"ssh": kvm_host(empty)})
    assert find_image(kvm_raw(tmp_path), runner, KNOWN, None) == {"present": False, "message": hint}


def test_image_ssh_failure_fails(tmp_path):
    results, _ = kvm_check("image", kvm_raw(tmp_path), {"vol-list": RunError})
    hint = "ssh to root@kvm.example.net failed"
    assert results == [CheckResult(f"{KVM}.storage_pool", "fail", hint)]
    runner = FakeRunner(stdout={"ssh": kvm_host({"vol-list": RunError})})
    assert find_image(kvm_raw(tmp_path), runner, KNOWN, None) == {"present": False, "message": hint}


def kvm_gate(tmp_path, overrides=None, measurement=False, **section):
    """Run the gate against the example KVM host for the example config with `section`."""
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(kvm_raw(tmp_path, **section)))
    cfg = load_config(path)
    runner = FakeRunner(stdout={"ssh": kvm_host(overrides)})
    return gate(cfg, cfg.provider("kvm"), runner, KNOWN, measurement=measurement), runner


def test_gate_kvm_all_ok_keys(fake_api, tmp_path):
    results, runner = kvm_gate(tmp_path)
    assert [x.key for x in results] == [
        f"{KVM}.jump_host",
        f"{KVM}.jump_host",
        f"{KVM}.jump_host",
        f"{KVM}.storage_pool",
        f"{KVM}.mgmt.bridge",
        f"{KVM}.storage_pool",
    ]
    assert all(x.status == "pass" for x in results)
    commands = runner.ssh_commands()
    assert commands[0] == "true"
    allowed = ("virsh --connect qemu:///system", "test -e /dev/kvm", "test -d")
    assert all(c == "true" or c.startswith(allowed) for c in commands)
    assert "test -d /sys/class/net/br0/bridge" in commands
    assert not [c for c in commands if "ip -j" in c or "ping" in c]
    assert fake_api.calls == []


def test_gate_kvm_without_dev_kvm_fails(tmp_path):
    results, runner = kvm_gate(tmp_path, {"/dev/kvm": RunError})
    assert failed(results) == [CheckResult(f"{KVM}.jump_host", "fail", NO_KVM)]
    assert results[-1] == failed(results)[0]
    assert not [c for c in runner.ssh_commands() if "pool-" in c]


def test_gate_kvm_missing_bridge_fails(tmp_path):
    results, _ = kvm_gate(tmp_path, {"test -d": RunError})
    hint = "bridge br0 not found on the host"
    assert failed(results) == [CheckResult(f"{KVM}.mgmt.bridge", "fail", hint)]


def test_gate_kvm_quotes_the_bridge_name(tmp_path):
    mgmt = {**NETWORK_MGMT, "bridge": "br0; x"}
    del mgmt["network"]
    _, runner = kvm_gate(tmp_path, mgmt=mgmt)
    assert "test -d '/sys/class/net/br0; x/bridge'" in runner.ssh_commands()


def test_gate_kvm_network_only_needs_no_iproute2(tmp_path):
    results, runner = kvm_gate(tmp_path, {"link show": RunError}, mgmt=NETWORK_MGMT)
    assert results and not failed(results)
    assert not [c for c in runner.ssh_commands() if "ip -j" in c or "test -d" in c]


def test_gate_kvm_inactive_mgmt_network_fails(tmp_path):
    results, _ = kvm_gate(tmp_path, {"net-list --name": "default\n"}, mgmt=NETWORK_MGMT)
    hint = "network olab-mgmt is not active, run virsh net-start olab-mgmt"
    assert failed(results) == [CheckResult(f"{KVM}.mgmt.network", "fail", hint)]


def test_gate_kvm_session_uri_connects_to_the_session(tmp_path):
    results, runner = kvm_gate(tmp_path, uri="qemu+ssh://root@kvm.example.net/session")
    assert not failed(results)
    virsh = [c for c in runner.ssh_commands() if c.startswith("virsh")]
    assert virsh and all(c.startswith("virsh --connect qemu:///session ") for c in virsh)


def test_gate_kvm_pool_inactive(tmp_path):
    results, runner = kvm_gate(tmp_path, {"pool-list --name": ""})
    hint = "pool default is not active, run virsh pool-start default"
    assert failed(results) == [CheckResult(f"{KVM}.storage_pool", "fail", hint)]
    assert results[-1].status == "fail"
    assert not [c for c in runner.ssh_commands() if "vol-list" in c or "test -d" in c]


def test_gate_kvm_missing_mgmt_network_fails(tmp_path):
    results, _ = kvm_gate(tmp_path, {"net-list": "default\n"}, mgmt=NETWORK_MGMT)
    hint = "network olab-mgmt does not exist, run olab prepare --provider kvm"
    assert failed(results) == [CheckResult(f"{KVM}.mgmt.network", "fail", hint)]
    assert all(x.status != "warn" for x in results)


def test_gate_kvm_outside_network_missing_fails(tmp_path):
    results, _ = kvm_gate(tmp_path, outside={"network": "olab-out"})
    hint = "network olab-out not found, the host has default, olab-mgmt"
    assert failed(results) == [CheckResult(f"{KVM}.outside.network", "fail", hint)]
    assert results[-1].key == f"{KVM}.outside.network"


def test_gate_kvm_drops_warnings(tmp_path):
    info = KVM_POOL_INFO.replace("Autostart:      yes", "Autostart:      no")
    results, _ = kvm_gate(tmp_path, {"pool-info": info})
    assert all(x.status == "pass" for x in results)


def test_gate_kvm_virsh_missing_fails_on_jump_host(tmp_path):
    results, _ = kvm_gate(tmp_path, {"version": RunError})
    assert [(x.key, x.status) for x in results] == [
        (f"{KVM}.jump_host", "pass"),
        (f"{KVM}.jump_host", "fail"),
    ]
    assert results[-1].message.startswith("virsh failed on the host, install libvirt")


def test_gate_kvm_missing_image_fails(tmp_path):
    results, _ = kvm_gate(tmp_path, {"vol-list": " Name  Path\n----\n"})
    hint = "base image not in pool default, run olab prepare --provider kvm"
    assert failed(results) == [CheckResult(f"{KVM}.storage_pool", "fail", hint)]


VMWARE_RAW = yaml.safe_load(EXAMPLE.read_text())
VMWARE_RAW["default_provider"] = "vmware"
VMW = "providers.vmware"
PASSWORD = "olab-test-password-4e7b"


def vmware_with_key(tmp_path, jump_host=None):
    key = tmp_path / "id_ed25519"
    key.write_text("not a real key\n")
    raw = copy.deepcopy(VMWARE_RAW)
    raw["ssh_private_key"] = str(key)
    if jump_host:
        raw["providers"]["vmware"]["jump_host"] = jump_host
    return raw


def fake_probe(monkeypatch, answer):
    """Replace vsphere_host.probe; `answer` is the version, or a VsphereError to raise."""
    calls = []

    def probe(server, insecure):
        calls.append((server, insecure))
        if isinstance(answer, VsphereError):
            raise answer
        return answer

    monkeypatch.setattr(vsphere_host, "probe", probe)
    return calls


def test_vsphere_host_passes(monkeypatch):
    calls = fake_probe(monkeypatch, "8.0.3")
    r = check_step("host", VMWARE_RAW, None, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{VMW}.server", "pass", "vSphere API answers, version 8.0.3")]
    assert calls == [("vcenter.example.net", False)]


def test_vsphere_host_certificate_error_points_at_insecure(monkeypatch):
    fake_probe(monkeypatch, VsphereError(CERTIFICATE_NOT_TRUSTED))
    r = check_step("host", VMWARE_RAW, None, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{VMW}.insecure", "fail", CERTIFICATE_NOT_TRUSTED)]
    down = "vcenter.example.net does not answer: timed out"
    fake_probe(monkeypatch, VsphereError(down))
    r = check_step("host", VMWARE_RAW, None, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{VMW}.server", "fail", down)]
    # Only the shared certificate message points at insecure, not any text that starts alike.
    other = "certificate store not readable: OSError"
    fake_probe(monkeypatch, VsphereError(other))
    r = check_step("host", VMWARE_RAW, None, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{VMW}.server", "fail", other)]


def test_secret_missing_names_the_variable(fake_vsphere):
    hint = "paste the password, or export {} before starting olab web"
    r = check_step("secret", VMWARE_RAW, None, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{VMW}.password_env", "fail", hint.format("VSPHERE_PASSWORD"))]
    raw = copy.deepcopy(VMWARE_RAW)
    raw["providers"]["vmware"]["password_env"] = "LAB_VC_PASSWORD"
    [x] = check_step("secret", raw, None, FakeRunner(), KNOWN)
    assert x.message == hint.format("LAB_VC_PASSWORD")
    del raw["providers"]["vmware"]["password_env"]
    [x] = check_step("secret", raw, None, FakeRunner(), KNOWN)
    assert x.message == hint.format("VSPHERE_PASSWORD")
    assert fake_vsphere.calls == []


def test_secret_passes(fake_vsphere):
    r = check_step("secret", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{VMW}.user", "pass", "login works, user may manage VMs")]
    assert fake_vsphere.calls == [("vcenter.example.net", "olab@vsphere.local", False)]


def test_secret_login_rejected_has_no_password(fake_vsphere):
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY, login=False))
    r = check_step("secret", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{VMW}.user", "fail", "login rejected")]
    assert all(PASSWORD not in x.message for x in r)


def test_secret_missing_privilege_is_named(fake_vsphere):
    held = vsphere_host.REQUIRED_PRIVILEGES - {"vApp.Import", "Folder.Create"}
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY, privileges=held))
    r = check_step("secret", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{VMW}.user", "fail", "user lacks Folder.Create, vApp.Import")]


def test_secret_closes_the_inventory(fake_vsphere):
    inventory = FakeInventory(EXAMPLE_INVENTORY)
    fake_vsphere(inventory)
    check_step("secret", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    assert inventory.closed
    lacking = FakeInventory(EXAMPLE_INVENTORY, privileges=frozenset())
    fake_vsphere(lacking)
    check_step("secret", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    assert lacking.closed


def test_vsphere_ssh_runs_true_on_jump_host(fake_api, tmp_path):
    r = FakeRunner()
    results = check_step("ssh", vmware_with_key(tmp_path), None, r, KNOWN)
    assert results == [
        CheckResult(f"{VMW}.jump_host", "pass", "ssh as olab@jump.example.net works")
    ]
    [(argv, _, _)] = r.calls
    assert argv[0] == "ssh" and argv[-2:] == ["olab@jump.example.net", "true"]
    assert fake_api.calls == []
    r = FakeRunner()
    results = check_step("ssh", vmware_with_key(tmp_path, "jump.example.net"), None, r, KNOWN)
    assert results == [CheckResult(f"{VMW}.jump_host", "pass", "ssh as jump.example.net works")]
    results = check_step("ssh", vmware_with_key(tmp_path, "-oProxyCommand=x"), None, r, KNOWN)
    assert [(x.key, x.status) for x in results] == [(f"{VMW}.jump_host", "fail")]


def _vmware_without_jump_host(tmp_path):
    raw = vmware_with_key(tmp_path)
    del raw["providers"]["vmware"]["jump_host"]
    raw["ssh_public_key"] = str(tmp_path / "id_ed25519.pub")
    return raw


def test_vsphere_ssh_without_jump_host_checks_the_keys(tmp_path):
    raw = _vmware_without_jump_host(tmp_path)
    (tmp_path / "id_ed25519.pub").write_text("not a real key\n")
    r = FakeRunner()
    results = check_step("ssh", raw, None, r, KNOWN)
    assert [(x.key, x.status) for x in results] == [
        ("ssh_private_key", "pass"),
        ("ssh_public_key", "pass"),
        (f"{VMW}.jump_host", "warn"),
    ]
    assert results[-1].message == NO_JUMP_HOST
    assert r.calls == []


def test_vsphere_ssh_without_jump_host_or_public_key_fails(tmp_path):
    raw = _vmware_without_jump_host(tmp_path)
    results = check_step("ssh", raw, None, FakeRunner(), KNOWN)
    pub = tmp_path / "id_ed25519.pub"
    assert CheckResult("ssh_public_key", "fail", f"{pub} not found") in results


def test_vsphere_ssh_without_jump_host_or_private_key_stops_there(tmp_path):
    raw = _vmware_without_jump_host(tmp_path)
    (tmp_path / "id_ed25519").unlink()
    results = check_step("ssh", raw, None, FakeRunner(), KNOWN)
    assert [(x.key, x.status) for x in results] == [("ssh_private_key", "fail")]


def test_vsphere_ssh_without_jump_host_reads_the_configured_public_key(tmp_path):
    raw = _vmware_without_jump_host(tmp_path)
    pub = tmp_path / "olab.pub"
    pub.write_text("not a real key\n")
    raw["ssh_public_key"] = str(pub)
    results = check_step("ssh", raw, None, FakeRunner(), KNOWN)
    assert CheckResult("ssh_public_key", "pass", f"{pub} found") in results


EMPTY_JUMP = "jump_host is empty, remove it from the config to run without a jump host"


@pytest.mark.parametrize("step", ["ssh", "networks"])
def test_vsphere_empty_jump_host_fails_like_the_config_loader(fake_vsphere, tmp_path, step):
    raw = vmware_with_key(tmp_path)
    raw["providers"]["vmware"]["jump_host"] = ""
    r = FakeRunner()
    results = check_step(step, raw, PASSWORD, r, KNOWN)
    assert CheckResult(f"{VMW}.jump_host", "fail", EMPTY_JUMP) in results
    assert not [x for x in results if x.status == "warn" and x.key == f"{VMW}.jump_host"]
    assert r.calls == []


def test_networks_vmware_without_jump_host_skips_the_ping(fake_vsphere, tmp_path):
    raw = _vmware_without_jump_host(tmp_path)
    r = FakeRunner()
    results = check_step("networks", raw, PASSWORD, r, KNOWN)
    found = by_key(results)
    assert found[f"{VMW}.mgmt.portgroup"].status == "pass"
    assert found[f"{VMW}.internal.switch"].status == "pass"
    assert found[f"{VMW}.jump_host"] == CheckResult(
        f"{VMW}.jump_host",
        "warn",
        "no jump host: mgmt ping skipped, only labs with a gateway can run on this provider",
    )
    assert failed(results) == [] and r.calls == []


def test_vsphere_choices_of_first_steps_are_empty(fake_vsphere):
    for step in ("host", "secret", "ssh"):
        assert choices(step, VMWARE_RAW, PASSWORD, provider="vmware") == {}


def inventory_with(**changes):
    """EXAMPLE_INVENTORY with dc1's keys replaced by `changes`."""
    data = copy.deepcopy(EXAMPLE_INVENTORY)
    data["dc1"].update(changes)
    return FakeInventory(data)


def test_placement_all_ok(fake_vsphere):
    inventory = FakeInventory(EXAMPLE_INVENTORY)
    fake_vsphere(inventory)
    r = check_step("placement", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    assert failed(r) == [] and [x for x in r if x.status == "warn"] == []
    found = by_key(r)
    assert set(found) == {
        f"{VMW}.datacenter",
        f"{VMW}.cluster",
        f"{VMW}.datastore",
        f"{VMW}.folder",
        f"{VMW}.host",
    }
    assert found[f"{VMW}.datastore"].message == "900 GiB free"
    assert inventory.closed
    assert all(PASSWORD not in x.message for x in r)


def test_placement_datacenter_missing_lists_the_names(fake_vsphere):
    raw = copy.deepcopy(VMWARE_RAW)
    raw["providers"]["vmware"]["datacenter"] = "dc9"
    r = check_step("placement", raw, PASSWORD, FakeRunner(), KNOWN)
    hint = "datacenter dc9 not found, vCenter has dc1"
    assert r == [CheckResult(f"{VMW}.datacenter", "fail", hint)]


def test_placement_datastore_missing_fails(fake_vsphere):
    fake_vsphere(inventory_with(datastores={"datastore2": 100}))
    r = check_step("placement", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    assert failed(r) == [CheckResult(f"{VMW}.datastore", "fail", "datastore datastore1 not in dc1")]


def test_placement_folder_missing_warns(fake_vsphere):
    fake_vsphere(inventory_with(folders=[]))
    r = check_step("placement", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    hint = "folder olab does not exist yet, olab prepare --provider vmware creates it"
    assert failed(r) == []
    assert by_key(r)[f"{VMW}.folder"] == CheckResult(f"{VMW}.folder", "warn", hint)


def test_placement_host_not_in_cluster_fails(fake_vsphere):
    raw = copy.deepcopy(VMWARE_RAW)
    raw["providers"]["vmware"]["host"] = "esx9.example.net"
    r = check_step("placement", raw, PASSWORD, FakeRunner(), KNOWN)
    hint = "host esx9.example.net not in cluster cluster1"
    assert failed(r) == [CheckResult(f"{VMW}.host", "fail", hint)]
    raw["providers"]["vmware"]["host"] = "esx1.example.net"
    r = check_step("placement", raw, PASSWORD, FakeRunner(), KNOWN)
    assert by_key(r)[f"{VMW}.host"].status == "pass"


def test_placement_no_drs_without_host_warns(fake_vsphere):
    cluster = {"hosts": ["esx1.example.net"], "drs": False}
    fake_vsphere(inventory_with(clusters={"cluster1": cluster}))
    hint = "cluster cluster1 has no DRS, set host or enable DRS"
    r = check_step("placement", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    assert by_key(r)[f"{VMW}.host"] == CheckResult(f"{VMW}.host", "warn", hint)
    raw = copy.deepcopy(VMWARE_RAW)
    del raw["providers"]["vmware"]["host"]
    r = check_step("placement", raw, PASSWORD, FakeRunner(), KNOWN)
    assert by_key(r)[f"{VMW}.host"] == CheckResult(f"{VMW}.host", "warn", hint)


def test_placement_without_password_or_login_fails(fake_vsphere):
    hint = "paste the password, or export VSPHERE_PASSWORD before starting olab web"
    r = check_step("placement", VMWARE_RAW, None, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{VMW}.password_env", "fail", hint)]
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY, login=False))
    r = check_step("placement", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    assert r == [CheckResult(f"{VMW}.user", "fail", "login rejected")]


def test_networks_vmware_portgroup_missing_fails(fake_vsphere, tmp_path):
    fake_vsphere(inventory_with(portgroups=["VM Network"]))
    r = check_step("networks", vmware_with_key(tmp_path), PASSWORD, FakeRunner(), KNOWN)
    hint = "port group PG-LAB-MGMT not in dc1"
    assert failed(r) == [CheckResult(f"{VMW}.mgmt.portgroup", "fail", hint)]
    raw = vmware_with_key(tmp_path)
    raw["providers"]["vmware"]["outside"] = {"portgroup": "PG-LAB-OUT"}
    fake_vsphere(inventory_with(portgroups=["PG-LAB-MGMT"]))
    r = check_step("networks", raw, PASSWORD, FakeRunner(), KNOWN)
    hint = "port group PG-LAB-OUT not in dc1"
    assert failed(r) == [CheckResult(f"{VMW}.outside.portgroup", "fail", hint)]


def test_networks_vmware_switch_missing_fails(fake_vsphere, tmp_path):
    fake_vsphere(inventory_with(switches=[]))
    r = check_step("networks", vmware_with_key(tmp_path), PASSWORD, FakeRunner(), KNOWN)
    hint = "switch DSwitch-Lab not in dc1"
    assert failed(r) == [CheckResult(f"{VMW}.internal.switch", "fail", hint)]
    raw = vmware_with_key(tmp_path)
    del raw["providers"]["vmware"]["internal"]["switch"]
    r = check_step("networks", raw, PASSWORD, FakeRunner(), KNOWN)
    hint = "internal.switch is required"
    assert failed(r) == [CheckResult(f"{VMW}.internal.switch", "fail", hint)]


def test_networks_vmware_pure_part_refuses_bridge(fake_vsphere, tmp_path):
    raw = vmware_with_key(tmp_path)
    raw["providers"]["vmware"]["mgmt"]["bridge"] = "vmbr0"
    r = FakeRunner()
    results = check_step("networks", raw, PASSWORD, r, KNOWN)
    assert results == [
        CheckResult(f"{VMW}.mgmt", "fail", "bridge is not a vmware key, use portgroup")
    ]
    assert r.calls == [] and fake_vsphere.calls == []


def test_networks_vmware_pings_over_jump_host(fake_vsphere, tmp_path):
    r = FakeRunner()
    results = check_step("networks", vmware_with_key(tmp_path), PASSWORD, r, KNOWN)
    assert failed(results) == []
    found = by_key(results)
    assert found[f"{VMW}.mgmt.portgroup"].status == "pass"
    assert found[f"{VMW}.internal.switch"].status == "pass"
    assert found[f"{VMW}.mgmt.gateway"] == CheckResult(
        f"{VMW}.mgmt.gateway", "pass", "gateway 203.0.113.1 answers ping"
    )
    assert found[f"{VMW}.mgmt.range"].status == "pass"
    targets = ssh_targets(r)
    assert ("olab@jump.example.net", "ping -c 1 -W 1 203.0.113.1") in targets
    assert any(cmd.startswith("for a in 203.0.113.100 ") for _, cmd in targets)
    assert all(PASSWORD not in x.message for x in results)


def test_template_found_passes(fake_vsphere):
    r = check_step("template", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    name = "olab-ubuntu-26.04-20260927"
    assert r == [CheckResult(f"{VMW}.template", "pass", f"template {name} found")]
    found = find_template(VMWARE_RAW, PASSWORD)
    assert found == {"template": name, "message": f"template {name} found"}


def test_template_half_finished_fails(fake_vsphere):
    name = "olab-ubuntu-26.04-20260927"
    fake_vsphere(inventory_with(templates={name: "vm"}))
    r = check_step("template", VMWARE_RAW, PASSWORD, FakeRunner(), KNOWN)
    hint = f"{name} is a VM, not a template, run olab prepare --provider vmware again"
    assert r == [CheckResult(f"{VMW}.template", "fail", hint)]
    assert find_template(VMWARE_RAW, PASSWORD) == {"template": None, "message": hint}


def test_template_missing_warns(fake_vsphere):
    fake_vsphere(inventory_with(templates={}))
    raw = copy.deepcopy(VMWARE_RAW)
    del raw["providers"]["vmware"]["template"]
    r = check_step("template", raw, PASSWORD, FakeRunner(), KNOWN)
    hint = (
        f"template {BASE_IMAGE.name} not deployed yet, "
        "run olab prepare --provider vmware after Save, then Check template"
    )
    assert r == [CheckResult(f"{VMW}.template", "warn", hint)]


def test_choices_vmware_placement_and_networks(fake_vsphere):
    assert choices("placement", VMWARE_RAW, PASSWORD, provider="vmware") == {
        "datacenters": ["dc1"],
        "clusters": ["cluster1"],
        "datastores": [{"name": "datastore1", "free_gib": 900}],
        "folders": ["olab"],
        "hosts": ["esx1.example.net"],
        "drs": True,
    }
    raw = copy.deepcopy(VMWARE_RAW)
    del raw["providers"]["vmware"]["datacenter"]
    del raw["providers"]["vmware"]["cluster"]
    assert choices("placement", raw, PASSWORD)["hosts"] == ["esx1.example.net"]
    assert choices("networks", VMWARE_RAW, PASSWORD) == {
        "portgroups": ["PG-LAB-MGMT", "PG-LAB-OUT", "VM Network"],
        "switches": ["DSwitch-Lab"],
    }
    assert choices("networks", VMWARE_RAW, None) == {}
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY, login=False))
    assert choices("placement", VMWARE_RAW, PASSWORD) == {}


def test_find_template_vmware_without_server_and_user_does_not_raise(fake_vsphere):
    raw = copy.deepcopy(VMWARE_RAW)
    del raw["providers"]["vmware"]["server"]
    del raw["providers"]["vmware"]["user"]
    message = f"{VMW}.server is missing"
    assert find_template(raw, PASSWORD) == {"template": None, "message": message}
    assert fake_vsphere.calls == []


def test_choices_vmware_typo_in_datacenter_or_cluster_keeps_the_dropdowns(fake_vsphere):
    full = choices("placement", VMWARE_RAW, PASSWORD)
    for field, typo in (("datacenter", "dc9"), ("cluster", "cluster9")):
        raw = copy.deepcopy(VMWARE_RAW)
        raw["providers"]["vmware"][field] = typo
        assert choices("placement", raw, PASSWORD) == full
    raw = copy.deepcopy(VMWARE_RAW)
    raw["providers"]["vmware"]["datacenter"] = "dc9"
    assert choices("networks", raw, PASSWORD) == choices("networks", VMWARE_RAW, PASSWORD)


def vmware_gate(
    tmp_path,
    monkeypatch,
    runner=None,
    mutate=None,
    password=PASSWORD,
    measurement=False,
    lab_memory_mib=0,
):
    """Run the gate on the example vmware config, `mutate` applied to its section."""
    if password is None:
        monkeypatch.delenv("VSPHERE_PASSWORD", raising=False)
    else:
        monkeypatch.setenv("VSPHERE_PASSWORD", password)
    raw = vmware_with_key(tmp_path)
    if mutate:
        mutate(raw["providers"]["vmware"])
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(raw))
    cfg = load_config(path)
    return gate(
        cfg,
        cfg.provider("vmware"),
        runner or FakeRunner(),
        KNOWN,
        measurement=measurement,
        lab_memory_mib=lab_memory_mib,
    )


def test_gate_vmware_all_ok_keys(fake_vsphere, fake_api, tmp_path, monkeypatch):
    inventory = FakeInventory(EXAMPLE_INVENTORY)
    fake_vsphere(inventory)
    r = FakeRunner()
    results = vmware_gate(tmp_path, monkeypatch, r)
    assert [x.key for x in results] == [
        f"{VMW}.jump_host",
        f"{VMW}.server",
        f"{VMW}.user",
        f"{VMW}.datacenter",
        f"{VMW}.cluster",
        f"{VMW}.datastore",
        f"{VMW}.internal.switch",
        f"{VMW}.mgmt.portgroup",
        f"{VMW}.folder",
        f"{VMW}.template",
    ]
    assert all(x.status == "pass" for x in results)
    assert results[2].message == "login works"
    assert all(PASSWORD not in x.message for x in results)
    assert inventory.closed
    # One login for the whole gate, one ssh probe, no Proxmox call.
    assert fake_vsphere.calls == [("vcenter.example.net", "olab@vsphere.local", False)]
    assert fake_vsphere.probes == [("vcenter.example.net", False)]
    assert [remote for _, remote in ssh_targets(r)] == ["true"]
    assert fake_api.calls == []
    for _, env, _ in r.calls:
        assert env is None or PASSWORD not in json.dumps(env)


def test_gate_vmware_without_jump_host_runs_no_ssh(fake_vsphere, tmp_path, monkeypatch):
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY))
    r = FakeRunner()
    results = vmware_gate(tmp_path, monkeypatch, r, mutate=lambda s: s.pop("jump_host"))
    key = tmp_path / "id_ed25519"
    assert results[0] == CheckResult("ssh_private_key", "pass", f"{key} found")
    assert [x.key for x in results][1:3] == [f"{VMW}.server", f"{VMW}.user"]
    assert all(x.status == "pass" for x in results)
    assert r.calls == []


def test_gate_vmware_without_jump_host_or_key_stops_before_login(
    fake_vsphere, tmp_path, monkeypatch
):
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY))
    r = FakeRunner()

    def mutate(section):
        section.pop("jump_host")
        (tmp_path / "id_ed25519").unlink()

    results = vmware_gate(tmp_path, monkeypatch, r, mutate=mutate)
    key = tmp_path / "id_ed25519"
    hint = f"{key} not found, run ssh-keygen -t ed25519 -f {key}"
    assert results == [CheckResult("ssh_private_key", "fail", hint)]
    assert fake_vsphere.calls == [] and r.calls == []


def test_gate_vmware_with_host_and_outside_checks_them(fake_vsphere, tmp_path, monkeypatch):
    def mutate(section):
        section["host"] = "esx1.example.net"
        section["outside"] = {"portgroup": "PG-LAB-OUT"}

    results = vmware_gate(tmp_path, monkeypatch, mutate=mutate)
    keys = [x.key for x in results]
    assert keys.index(f"{VMW}.host") == keys.index(f"{VMW}.datastore") + 1
    assert keys.index(f"{VMW}.outside.portgroup") == keys.index(f"{VMW}.mgmt.portgroup") + 1
    assert failed(results) == []


def test_gate_vmware_login_rejected(fake_vsphere, tmp_path, monkeypatch):
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY, login=False))
    results = vmware_gate(tmp_path, monkeypatch)
    assert failed(results) == [CheckResult(f"{VMW}.user", "fail", "login rejected")]
    assert results[-1].key == f"{VMW}.user"
    assert all(PASSWORD not in x.message for x in results)


def test_gate_vmware_leaves_privileges_to_the_password_step(fake_vsphere, tmp_path, monkeypatch):
    # The gate proves the login only; the wizard's password step reads the privileges.
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY, privileges=frozenset()))
    results = vmware_gate(tmp_path, monkeypatch)
    assert failed(results) == []
    assert CheckResult(f"{VMW}.user", "pass", "login works") in results


def test_gate_vmware_missing_password_names_the_variable(fake_vsphere, tmp_path, monkeypatch):
    results = vmware_gate(tmp_path, monkeypatch, password=None)
    hint = "environment variable VSPHERE_PASSWORD is not set, export it with the vmware password"
    assert failed(results) == [CheckResult(f"{VMW}.password_env", "fail", hint)]
    assert fake_vsphere.calls == []


def test_gate_vmware_server_down_stops_before_login(fake_vsphere, tmp_path, monkeypatch):
    fake_probe(monkeypatch, VsphereError(CERTIFICATE_NOT_TRUSTED))
    results = vmware_gate(tmp_path, monkeypatch)
    assert failed(results) == [CheckResult(f"{VMW}.insecure", "fail", CERTIFICATE_NOT_TRUSTED)]
    assert fake_vsphere.calls == []


def test_gate_vmware_jump_host_failure_stops_first(fake_vsphere, tmp_path, monkeypatch):
    results = vmware_gate(tmp_path, monkeypatch, FakeRunner(fail_on="ssh"))
    assert [(x.key, x.status) for x in results] == [(f"{VMW}.jump_host", "fail")]
    assert fake_vsphere.probes == [] and fake_vsphere.calls == []


def test_gate_vmware_half_finished_template_fails(fake_vsphere, tmp_path, monkeypatch):
    name = "olab-ubuntu-26.04-20260927"
    fake_vsphere(inventory_with(templates={name: "vm"}))
    results = vmware_gate(tmp_path, monkeypatch)
    hint = f"{name} is a VM, not a template, run olab prepare --provider vmware again"
    assert failed(results) == [CheckResult(f"{VMW}.template", "fail", hint)]
    fake_vsphere(inventory_with(templates={}))
    results = vmware_gate(tmp_path, monkeypatch)
    hint = f"template {name} not deployed, run olab prepare --provider vmware"
    assert failed(results) == [CheckResult(f"{VMW}.template", "fail", hint)]


def test_gate_vmware_outside_portgroup_missing_fails(fake_vsphere, tmp_path, monkeypatch):
    fake_vsphere(inventory_with(portgroups=["PG-LAB-MGMT"]))

    def mutate(section):
        section["outside"] = {"portgroup": "PG-LAB-OUT"}

    results = vmware_gate(tmp_path, monkeypatch, mutate=mutate)
    hint = "port group PG-LAB-OUT not in dc1"
    assert failed(results) == [CheckResult(f"{VMW}.outside.portgroup", "fail", hint)]
    assert results[-1].key == f"{VMW}.outside.portgroup"


def test_gate_vmware_folder_missing_fails(fake_vsphere, tmp_path, monkeypatch):
    fake_vsphere(inventory_with(folders=[]))
    results = vmware_gate(tmp_path, monkeypatch)
    hint = "folder olab does not exist, run olab prepare --provider vmware"
    assert failed(results) == [CheckResult(f"{VMW}.folder", "fail", hint)]
    assert results[-1].key == f"{VMW}.folder"


def test_gate_vmware_drops_the_drs_warning(fake_vsphere, tmp_path, monkeypatch):
    cluster = {"hosts": ["esx1.example.net"], "drs": False}
    fake_vsphere(inventory_with(clusters={"cluster1": cluster}))
    results = vmware_gate(tmp_path, monkeypatch)
    assert all(x.status == "pass" for x in results)
    assert f"{VMW}.host" not in [x.key for x in results]


def test_gate_vmware_datastore_missing_stops_the_gate(fake_vsphere, tmp_path, monkeypatch):
    inventory = inventory_with(datastores={"datastore2": 100})
    fake_vsphere(inventory)
    results = vmware_gate(tmp_path, monkeypatch)
    hint = "datastore datastore1 not in dc1"
    assert failed(results) == [CheckResult(f"{VMW}.datastore", "fail", hint)]
    assert results[-1].key == f"{VMW}.datastore"
    assert inventory.closed


def test_gate_vmware_lookup_error_fails_on_the_group(fake_vsphere, tmp_path, monkeypatch):
    inventory = FakeInventory(EXAMPLE_INVENTORY)

    def broken(dc):
        raise VsphereError("switches not readable: HTTPException")

    inventory.switches = broken
    fake_vsphere(inventory)
    results = vmware_gate(tmp_path, monkeypatch)
    hint = "switches not readable: HTTPException"
    assert failed(results) == [CheckResult(f"{VMW}.internal.switch", "fail", hint)]
    assert inventory.closed


# --- A lab marked `measurement: true` ---

MEASUREMENT = f"{VMW}.measurement"

ALL_PRIVILEGES = vsphere_host.REQUIRED_PRIVILEGES | vsphere_host.MEASUREMENT_PRIVILEGES


def _pinned(raw):
    raw["host"] = "esx1.example.net"


def _measurement_result(results):
    return next(x for x in results if x.key == MEASUREMENT)


def test_measurement_passes_with_host_drs_and_privileges(fake_vsphere, tmp_path, monkeypatch):
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY, privileges=ALL_PRIVILEGES))
    results = vmware_gate(tmp_path, monkeypatch, mutate=_pinned, measurement=True)
    assert failed(results) == []
    assert _measurement_result(results).status == "pass"


def test_measurement_without_host_fails(fake_vsphere, tmp_path, monkeypatch):
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY, privileges=ALL_PRIVILEGES))
    results = vmware_gate(tmp_path, monkeypatch, measurement=True)
    bad = _measurement_result(results)
    assert bad.status == "fail"
    assert "providers.vmware.host" in bad.message


def test_measurement_on_a_cluster_without_drs_fails(fake_vsphere, tmp_path, monkeypatch):
    data = copy.deepcopy(EXAMPLE_INVENTORY)
    data["dc1"]["clusters"]["cluster1"]["drs"] = False
    fake_vsphere(FakeInventory(data, privileges=ALL_PRIVILEGES))
    results = vmware_gate(tmp_path, monkeypatch, mutate=_pinned, measurement=True)
    bad = _measurement_result(results)
    assert bad.status == "fail"
    assert "DRS" in bad.message


def test_measurement_without_the_privileges_fails(fake_vsphere, tmp_path, monkeypatch):
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY))
    results = vmware_gate(tmp_path, monkeypatch, mutate=_pinned, measurement=True)
    bad = _measurement_result(results)
    assert bad.status == "fail"
    assert "Host.Inventory.EditCluster" in bad.message


def test_measurement_names_the_one_missing_privilege(fake_vsphere, tmp_path, monkeypatch):
    """Each measurement privilege is reported on its own, not only the first of the pair."""
    fake_vsphere(
        FakeInventory(
            EXAMPLE_INVENTORY,
            privileges=ALL_PRIVILEGES - {"VirtualMachine.Config.Resource"},
        )
    )
    results = vmware_gate(tmp_path, monkeypatch, mutate=_pinned, measurement=True)
    bad = _measurement_result(results)
    assert bad.status == "fail"
    assert "VirtualMachine.Config.Resource" in bad.message
    assert "Host.Inventory.EditCluster" not in bad.message


def test_measurement_larger_than_the_host_fails(fake_vsphere, tmp_path, monkeypatch):
    """A reservation the host cannot back fails `tofu apply` after the VMs exist."""
    data = copy.deepcopy(EXAMPLE_INVENTORY)
    data["dc1"]["clusters"]["cluster1"]["host_memory_mib"] = {"esx1.example.net": 65536}
    fake_vsphere(FakeInventory(data, privileges=ALL_PRIVILEGES))
    results = vmware_gate(
        tmp_path, monkeypatch, mutate=_pinned, measurement=True, lab_memory_mib=98304
    )
    bad = _measurement_result(results)
    assert bad.status == "fail"
    assert "96 GiB" in bad.message and "64 GiB" in bad.message


def test_measurement_that_fits_the_host_passes(fake_vsphere, tmp_path, monkeypatch):
    data = copy.deepcopy(EXAMPLE_INVENTORY)
    data["dc1"]["clusters"]["cluster1"]["host_memory_mib"] = {"esx1.example.net": 65536}
    fake_vsphere(FakeInventory(data, privileges=ALL_PRIVILEGES))
    results = vmware_gate(
        tmp_path, monkeypatch, mutate=_pinned, measurement=True, lab_memory_mib=65536
    )
    assert failed(results) == []


def test_measurement_privileges_held_on_the_cluster_not_the_root_pass(
    fake_vsphere, tmp_path, monkeypatch
):
    data = copy.deepcopy(EXAMPLE_INVENTORY)
    data["dc1"]["clusters"]["cluster1"]["privileges"] = set(ALL_PRIVILEGES)
    fake_vsphere(FakeInventory(data))
    results = vmware_gate(tmp_path, monkeypatch, mutate=_pinned, measurement=True)
    assert failed(results) == []


def test_an_ordinary_lab_is_unaffected_by_a_vcenter_lacking_them(
    fake_vsphere, tmp_path, monkeypatch
):
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY))
    results = vmware_gate(tmp_path, monkeypatch, mutate=_pinned)
    assert failed(results) == []
    assert MEASUREMENT not in [x.key for x in results]


def test_measurement_on_kvm_without_numa_fails(tmp_path):
    results, _ = kvm_gate(tmp_path, measurement=True)
    bad = [x for x in failed(results) if "numa" in x.message]
    assert len(bad) == 1
    assert "providers.kvm.numa" in bad[0].message


def test_an_ordinary_kvm_lab_needs_no_numa(tmp_path):
    results, _ = kvm_gate(tmp_path)
    assert [x for x in failed(results) if "numa" in x.message] == []


def test_measurement_on_kvm_without_numa_still_reports_the_rest_of_the_host(tmp_path):
    """The refusal must not cost the diagnostics: `olab check -f` exists to show them."""
    results, _ = kvm_gate(tmp_path, measurement=True)
    keys = [x.key for x in results]
    assert f"{KVM}.numa" in keys
    assert f"{KVM}.storage_pool" in keys
    assert f"{KVM}.mgmt.bridge" in keys
    assert keys[-1] == f"{KVM}.numa"


def test_measurement_privileges_held_at_the_root_only_pass(fake_vsphere, tmp_path, monkeypatch):
    """A root grant propagates down, so reading the cluster still finds it.

    This pins the outcome, not the entity read: propagation means the cluster's set is a
    superset of the root's, so no root grant can fail here. The entity choice is pinned by
    test_measurement_privileges_held_on_the_cluster_not_the_root_pass, where it is the
    cluster grant alone that decides.
    """
    data = copy.deepcopy(EXAMPLE_INVENTORY)
    data["dc1"]["clusters"]["cluster1"]["privileges"] = set(vsphere_host.REQUIRED_PRIVILEGES)
    fake_vsphere(FakeInventory(data, privileges=ALL_PRIVILEGES))
    results = vmware_gate(tmp_path, monkeypatch, mutate=_pinned, measurement=True)
    assert failed(results) == []
