# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import copy
import json

import pytest
import yaml

from olab.checks import (
    GUEST_AGENT_PRIVILEGES,
    REQUIRED_PRIVILEGES,
    STEPS,
    CheckResult,
    check_step,
    choices,
    failed,
    gate,
)
from olab.config import load_config
from olab.proxmox import ApiError
from tests.helpers import EXAMPLE, EXAMPLE_API, TOKEN, FakeRunner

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


def test_gate_other_provider_is_empty(fake_api, tmp_path, monkeypatch):
    cfg = gate_config(tmp_path, monkeypatch)
    assert gate(cfg, cfg.provider("kvm"), FakeRunner(), KNOWN) == []
    assert fake_api.calls == []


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
