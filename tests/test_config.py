# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

import pytest
import yaml

from olab.config import ConfigError, NumaNode, load_config, parse_cpuset

EXAMPLE = Path(__file__).parent / "fixtures" / "config.example.yml"


def _load_modified(tmp_path, mutate):
    data = yaml.safe_load(EXAMPLE.read_text())
    mutate(data)
    p = tmp_path / "config.yml"
    p.write_text(yaml.safe_dump(data))
    return load_config(p)


def _error(tmp_path, mutate) -> ConfigError:
    with pytest.raises(ConfigError) as ei:
        _load_modified(tmp_path, mutate)
    return ei.value


def test_loads_example():
    cfg = load_config(EXAMPLE)
    pve = cfg.provider("proxmox")
    assert pve.mgmt.range_start == IPv4Address("192.0.2.100")
    assert pve.mgmt.range_end == IPv4Address("192.0.2.199")
    assert pve.mgmt.cidr == IPv4Network("192.0.2.0/24")
    assert pve.mgmt.dns == [IPv4Address("192.0.2.1")]
    assert pve.vm_id_range == (7000, 7999)
    assert pve.vlan_range == (3000, 3099)
    assert pve.internal_bridge == "vmbr1"
    assert pve.template_vm_id == 9100
    assert cfg.default_provider == "proxmox"
    assert cfg.ssh_public_key == Path.home() / ".ssh" / "id_ed25519.pub"
    assert cfg.provider("kvm").mgmt.bridge == "br0"


@pytest.mark.parametrize("provider", ["proxmox", "kvm"])
def test_jump_host_that_is_an_ssh_option_errors(tmp_path, provider):
    def mutate(d):
        d["providers"][provider]["jump_host"] = "-oProxyCommand=true"

    e = _error(tmp_path, mutate)
    assert e.path == f"providers.{provider}.jump_host"
    assert e.message == "-oProxyCommand=true is not a host name"


def test_olab_config_env(monkeypatch):
    monkeypatch.setenv("OLAB_CONFIG", str(EXAMPLE))
    assert load_config().provider("kvm").storage_pool == "default"


def test_missing_token_env_errors(monkeypatch):
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN", raising=False)
    pve = load_config(EXAMPLE).provider("proxmox")
    with pytest.raises(ConfigError, match="PROXMOX_VE_API_TOKEN"):
        pve.secret()


def test_token_read_at_call_time_and_not_exposed(monkeypatch):
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", "s3cret-value")
    pve = load_config(EXAMPLE).provider("proxmox")
    assert pve.secret() == "s3cret-value"
    assert "s3cret-value" not in repr(pve)
    assert "s3cret-value" not in str(pve)
    assert "s3cret-value" not in repr(pve.__dict__)


def test_range_outside_cidr(tmp_path):
    def mutate(d):
        d["providers"]["proxmox"]["mgmt"]["range"] = "203.0.113.10-203.0.113.20"

    assert _error(tmp_path, mutate).path == "providers.proxmox.mgmt.range"


def test_gateway_outside_cidr(tmp_path):
    def mutate(d):
        d["providers"]["proxmox"]["mgmt"]["gateway"] = "203.0.113.1"

    assert _error(tmp_path, mutate).path == "providers.proxmox.mgmt.gateway"


def test_range_reversed(tmp_path):
    def mutate(d):
        d["providers"]["proxmox"]["mgmt"]["range"] = "192.0.2.199-192.0.2.100"

    assert _error(tmp_path, mutate).path == "providers.proxmox.mgmt.range"


def test_vlan_range_reversed(tmp_path):
    def mutate(d):
        d["providers"]["proxmox"]["internal"]["vlan_range"] = "3099-3000"

    assert _error(tmp_path, mutate).path == "providers.proxmox.internal.vlan_range"


@pytest.mark.parametrize("keys", [{"bridge": "br0", "network": "olab-mgmt"}, {}])
def test_kvm_mgmt_bridge_xor_network(tmp_path, keys):
    def mutate(d):
        m = d["providers"]["kvm"]["mgmt"]
        m.pop("bridge")
        m.update(keys)

    assert _error(tmp_path, mutate).path == "providers.kvm.mgmt"


def test_kvm_mgmt_network_alone_is_valid(tmp_path):
    def mutate(d):
        m = d["providers"]["kvm"]["mgmt"]
        m.pop("bridge")
        m["network"] = "olab-mgmt"

    cfg = _load_modified(tmp_path, mutate)
    assert cfg.provider("kvm").mgmt.network == "olab-mgmt"
    assert cfg.provider("kvm").mgmt.bridge is None


def test_proxmox_mgmt_requires_bridge(tmp_path):
    def mutate(d):
        del d["providers"]["proxmox"]["mgmt"]["bridge"]

    assert _error(tmp_path, mutate).path == "providers.proxmox.mgmt"


def test_unknown_provider():
    with pytest.raises(ConfigError):
        load_config(EXAMPLE).provider("aws")


def test_unknown_provider_in_file(tmp_path):
    def mutate(d):
        d["providers"]["aws"] = {}

    assert _error(tmp_path, mutate).path == "providers.aws"


def test_missing_required_key(tmp_path):
    def mutate(d):
        del d["providers"]["proxmox"]["node"]

    assert _error(tmp_path, mutate).path == "providers.proxmox.node"


def test_default_provider_must_exist(tmp_path):
    def mutate(d):
        del d["providers"]["proxmox"]
        d["default_provider"] = "proxmox"

    assert _error(tmp_path, mutate).path == "default_provider"


def test_default_provider_optional(tmp_path):
    def mutate(d):
        del d["default_provider"]

    assert _load_modified(tmp_path, mutate).default_provider is None


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yml")


def test_schema_error_does_not_echo_value(tmp_path):
    def mutate(d):
        d["providers"]["proxmox"]["api_token_env"] = "tok@en!x=y"

    err = _error(tmp_path, mutate)
    assert err.path == "providers.proxmox.api_token_env"
    assert "tok@en!x=y" not in str(err)


def test_malformed_yaml_does_not_echo_content(tmp_path):
    p = tmp_path / "config.yml"
    p.write_text("providers: [\nsecret: tok@en!x=y\n  - : }{\n")
    with pytest.raises(ConfigError) as ei:
        load_config(p)
    assert "tok@en!x=y" not in str(ei.value)
    assert "line" in str(ei.value)


def test_unreadable_path_is_config_error(tmp_path):
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path)


def test_key_paths_expand_against_olab_host_home(monkeypatch):
    # In the container HOME is container-local; the wrapper passes the host home (#44).
    monkeypatch.setenv("OLAB_HOST_HOME", "/host/home")
    cfg = load_config(EXAMPLE)
    assert cfg.ssh_public_key == Path("/host/home/.ssh/id_ed25519.pub")
    assert cfg.ssh_private_key == Path("/host/home/.ssh/id_ed25519")


def test_loads_vmware_example():
    vmw = load_config(EXAMPLE).provider("vmware")
    assert vmw.server == "vcenter.example.net"
    assert vmw.password_env == "VSPHERE_PASSWORD"
    assert vmw.switch == "DSwitch-Lab"
    assert vmw.vlan_range == (3000, 3099)
    assert vmw.vm_id_range is None
    assert vmw.mgmt.portgroup == "PG-LAB-MGMT"
    assert vmw.mgmt.bridge is None
    assert vmw.host is None
    assert vmw.template == "olab-ubuntu-26.04-20260927"
    assert vmw.jump_host == "olab@jump.example.net"


def test_vmware_mgmt_rejects_bridge(tmp_path):
    def mutate(d):
        d["providers"]["vmware"]["mgmt"]["bridge"] = "vmbr0"

    assert _error(tmp_path, mutate).path == "providers.vmware.mgmt"


def test_vmware_mgmt_requires_portgroup(tmp_path):
    def mutate(d):
        del d["providers"]["vmware"]["mgmt"]["portgroup"]

    assert _error(tmp_path, mutate).path == "providers.vmware.mgmt"


def test_portgroup_is_vmware_only(tmp_path):
    def mutate(d):
        d["providers"]["kvm"]["mgmt"]["portgroup"] = "PG"

    assert _error(tmp_path, mutate).path == "providers.kvm.mgmt"


def test_vmware_requires_switch(tmp_path):
    def mutate(d):
        del d["providers"]["vmware"]["internal"]["switch"]

    assert _error(tmp_path, mutate).path == "providers.vmware.internal.switch"


def test_vmware_password_from_env(monkeypatch):
    vmw = load_config(EXAMPLE).provider("vmware")
    monkeypatch.delenv("VSPHERE_PASSWORD", raising=False)
    with pytest.raises(ConfigError) as ei:
        vmw.secret()
    assert ei.value.path == "providers.vmware.password_env"
    assert "VSPHERE_PASSWORD" in str(ei.value)
    monkeypatch.setenv("VSPHERE_PASSWORD", "s3cret-value")
    assert vmw.secret() == "s3cret-value"
    assert "s3cret-value" not in repr(vmw)


def test_internal_cidr_defaults_to_198_18(tmp_path):
    def mutate(d):
        for name in ("proxmox", "vmware"):
            del d["providers"][name]["internal"]["cidr"]
        del d["providers"]["kvm"]["internal"]

    cfg = _load_modified(tmp_path, mutate)
    for name in ("proxmox", "kvm", "vmware"):
        assert cfg.provider(name).internal_cidr == IPv4Network("198.18.0.0/16")


@pytest.mark.parametrize("name", ["proxmox", "kvm", "vmware"])
def test_internal_cidr_custom(tmp_path, name):
    def mutate(d):
        d["providers"][name].setdefault("internal", {})["cidr"] = "198.19.0.0/16"

    cfg = _load_modified(tmp_path, mutate)
    assert cfg.provider(name).internal_cidr == IPv4Network("198.19.0.0/16")


@pytest.mark.parametrize("name", ["proxmox", "kvm", "vmware"])
@pytest.mark.parametrize(
    ("cidr", "message"),
    [
        ("198.18.0.0/25", "/24 or shorter"),
        ("198.18.1.0/16", "host bits"),
        ("198.18.0.0", "needs a prefix length"),
    ],
)
def test_internal_cidr_rejected(tmp_path, name, cidr, message):
    def mutate(d):
        d["providers"][name].setdefault("internal", {})["cidr"] = cidr

    err = _error(tmp_path, mutate)
    assert err.path == f"providers.{name}.internal.cidr"
    assert message in err.message


def test_outside_optional():
    for name in ("proxmox", "kvm", "vmware"):
        assert load_config(EXAMPLE).provider(name).outside is None


def test_outside_proxmox(tmp_path):
    def mutate(d):
        d["providers"]["proxmox"]["outside"] = {"bridge": "vmbr0", "vlan": 20}

    out = _load_modified(tmp_path, mutate).provider("proxmox").outside
    assert out is not None
    assert out.bridge == "vmbr0"
    assert out.vlan == 20


@pytest.mark.parametrize("keys", [{"bridge": "br0", "network": "olab-out"}, {}])
def test_outside_kvm_needs_one_of(tmp_path, keys):
    def mutate(d):
        d["providers"]["kvm"]["outside"] = keys

    assert _error(tmp_path, mutate).path == "providers.kvm.outside"


def test_outside_vmware_portgroup_only(tmp_path):
    def mutate(d):
        d["providers"]["vmware"]["outside"] = {"bridge": "br0"}

    assert _error(tmp_path, mutate).path == "providers.vmware.outside"

    def ok(d):
        d["providers"]["vmware"]["outside"] = {"portgroup": "PG-LAB-OUT"}

    assert _load_modified(tmp_path, ok).provider("vmware").outside.portgroup == "PG-LAB-OUT"


def test_numa_parsed(tmp_path):
    def mutate(d):
        d["providers"]["proxmox"]["numa"] = [
            {"cpus": "0-3", "memory_gib": 32},
            {"cpus": "4,5,6-7", "memory_gib": 16},
        ]

    pve = _load_modified(tmp_path, mutate).provider("proxmox")
    assert pve.numa == (NumaNode("0-3", 4, 32768), NumaNode("4,5,6-7", 4, 16384))
    assert load_config(EXAMPLE).provider("proxmox").numa is None


@pytest.mark.parametrize("cpus", ["0-3, 8", "0-3,", "7-4", "a-b", ""])
def test_numa_cpus_rejects_malformed(tmp_path, cpus):
    def mutate(d):
        d["providers"]["kvm"]["numa"] = [{"cpus": cpus, "memory_gib": 8}]

    assert _error(tmp_path, mutate).path == "providers.kvm.numa[0].cpus"


def test_numa_cpus_rejects_overlap(tmp_path):
    def mutate(d):
        d["providers"]["kvm"]["numa"] = [
            {"cpus": "0-3", "memory_gib": 8},
            {"cpus": "3-7", "memory_gib": 8},
        ]

    err = _error(tmp_path, mutate)
    assert err.path == "providers.kvm.numa[1].cpus" and "3" in err.message


def test_numa_empty_list_rejected(tmp_path):
    def mutate(d):
        d["providers"]["kvm"]["numa"] = []

    assert _error(tmp_path, mutate).path == "providers.kvm.numa"


def test_numa_not_a_vmware_key(tmp_path):
    def mutate(d):
        d["providers"]["vmware"]["numa"] = [{"cpus": "0-3", "memory_gib": 8}]

    assert _error(tmp_path, mutate).path == "providers.vmware.numa"


def test_parse_cpuset():
    assert parse_cpuset("4,5,6-7,0", "x") == [0, 4, 5, 6, 7]


def test_proxmox_password_env_is_unknown(tmp_path):
    def mutate(d):
        d["providers"]["proxmox"]["password_env"] = "PROXMOX_VE_PASSWORD"

    err = _error(tmp_path, mutate)
    assert err.path == "providers.proxmox.password_env"
    assert "not a known key" in str(err)


def test_vmware_without_jump_host_loads(tmp_path):
    def mutate(d):
        del d["providers"]["vmware"]["jump_host"]

    assert _load_modified(tmp_path, mutate).provider("vmware").jump_host is None


def test_vmware_empty_jump_host_is_an_error(tmp_path):
    def mutate(d):
        d["providers"]["vmware"]["jump_host"] = ""

    assert _error(tmp_path, mutate).path == "providers.vmware.jump_host"


@pytest.mark.parametrize("provider", ["proxmox", "kvm"])
def test_jump_host_still_required_off_vmware(tmp_path, provider):
    def mutate(d):
        del d["providers"][provider]["jump_host"]

    error = _error(tmp_path, mutate)
    assert "jump_host" in str(error)
    assert error.path == f"providers.{provider}.jump_host"


def _write(tmp_path, data):
    p = tmp_path / "config.yml"
    p.write_text(yaml.safe_dump(data))
    return p


def test_compose_provider_needs_no_keys(tmp_path):
    cfg = load_config(_write(tmp_path, {"providers": {"compose": {}}}))
    compose = cfg.provider("compose")
    assert compose.mgmt is None
    assert compose.jump_host is None
    assert compose.internal_cidr == IPv4Network("198.18.0.0/16")
    assert cfg.ssh_public_key is None
    assert cfg.ssh_private_key is None


def test_compose_internal_cidr(tmp_path):
    data = {"providers": {"compose": {"internal": {"cidr": "198.18.64.0/18"}}}}
    cfg = load_config(_write(tmp_path, data))
    assert cfg.provider("compose").internal_cidr == IPv4Network("198.18.64.0/18")


def test_compose_default_provider(tmp_path):
    data = {"default_provider": "compose", "providers": {"compose": {}}}
    assert load_config(_write(tmp_path, data)).default_provider == "compose"


def test_vm_provider_still_needs_keys(tmp_path):
    def mutate(d):
        kvm = d["providers"]["kvm"]
        d["providers"] = {"compose": {}, "kvm": kvm}
        d.pop("default_provider", None)
        del d["ssh_private_key"]

    assert _error(tmp_path, mutate).path == "ssh_private_key"


def test_compose_rejects_vm_keys(tmp_path):
    mgmt = yaml.safe_load(EXAMPLE.read_text())["providers"]["kvm"]["mgmt"]
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, {"providers": {"compose": {"mgmt": mgmt}}}))
