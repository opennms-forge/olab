# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import dataclasses
from pathlib import Path

import pytest

from olab import libvirt_host
from olab.config import ConfigError, load_config
from olab.libvirt_host import (
    VIRSH,
    bridge_address,
    bridges,
    command,
    connect_uri,
    default_gateway,
    jump_argv,
    names,
    network_address,
    pool,
    pool_info,
    remote,
    virsh,
    volume_names,
)
from olab.run import RunError
from tests.helpers import KVM_HOST, FakeRunner, kvm_host

KNOWN = Path("/known_hosts")
KEY = Path("/keys/id")


def test_virsh_connects_to_the_system_uri():
    assert VIRSH == ("virsh", "--connect", "qemu:///system")


def test_jump_argv_is_the_checks_alias():
    from olab import checks

    assert checks._jump_argv is jump_argv
    argv = jump_argv(KEY, "root@kvm.example.net:2222", KNOWN)
    assert argv[0] == "ssh" and argv[-3:] == ["-p", "2222", "root@kvm.example.net"]


def test_remote_runs_the_command_on_the_jump_host_captured():
    r = FakeRunner(stdout={"ssh": kvm_host()})
    env = {"PATH": "/usr/bin"}
    out = remote(
        r, KEY, "root@kvm.example.net", KNOWN, env, "virsh --connect qemu:///system version"
    )
    assert out == KVM_HOST["version"]
    argv, called_env, _ = r.calls[0]
    assert argv[-2:] == ["root@kvm.example.net", "virsh --connect qemu:///system version"]
    assert called_env == env


def test_remote_raises_run_error():
    r = FakeRunner(stdout={"ssh": kvm_host({"version": RunError})})
    with pytest.raises(RunError):
        remote(r, KEY, "root@kvm.example.net", KNOWN, None, "virsh version")


def test_pool_reads_type_and_path():
    assert pool(KVM_HOST["pool-dumpxml"]) == ("dir", "/var/lib/libvirt/images")


def test_pool_without_type_or_path():
    assert pool("<pool><name>default</name></pool>") == (None, "")


@pytest.mark.parametrize("text", ["", "not xml", "<pool type='dir'>"])
def test_pool_malformed_is_empty(text):
    assert pool(text) == ("", "")


def test_pool_info_reads_key_value_lines():
    info = pool_info(KVM_HOST["pool-info"])
    assert info["State"] == "running"
    assert info["Autostart"] == "yes"
    assert info["Available"] == "900.00 GiB"


@pytest.mark.parametrize("text", ["", "no colon here\n\n"])
def test_pool_info_malformed_is_empty(text):
    assert pool_info(text) == {}


def test_bridges_lists_names():
    assert bridges(KVM_HOST["link show"]) == ["br0", "virbr0"]


@pytest.mark.parametrize("text", ["", "not json", "{}", "[1, 2]", '[{"name": "br0"}]'])
def test_bridges_malformed_is_empty(text):
    assert bridges(text) == []


def test_bridge_address_reads_the_first_inet():
    assert bridge_address(KVM_HOST["addr show"]) == ("198.51.100.0/24", "198.51.100.10")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "{}",
        "[]",
        '[{"ifname": "br0"}]',
        '[{"ifname": "br0", "addr_info": [{"family": "inet6", "local": "fe80::1"}]}]',
        '[{"addr_info": [{"family": "inet", "local": "not an ip", "prefixlen": 24}]}]',
        '[{"addr_info": [{"family": "inet", "local": "198.51.100.10"}]}]',
    ],
)
def test_bridge_address_malformed_is_none(text):
    assert bridge_address(text) is None


def test_network_address_reads_ip_and_netmask():
    assert network_address(KVM_HOST["net-dumpxml"]) == ("198.51.100.0/24", "198.51.100.1")


def test_network_address_reads_a_prefix():
    xml = "<network><ip address='198.51.100.1' prefix='25'/></network>"
    assert network_address(xml) == ("198.51.100.0/25", "198.51.100.1")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not xml",
        "<network><name>olab-mgmt</name></network>",
        "<network><ip address='nonsense' netmask='255.255.255.0'/></network>",
        "<network><ip address='198.51.100.1'/></network>",
    ],
)
def test_network_address_malformed_is_none(text):
    assert network_address(text) is None


def test_names_skips_blank_lines():
    assert names(KVM_HOST["net-list"]) == ["default", "olab-mgmt"]
    assert names("\n  default  \n\n") == ["default"]
    assert names("") == []


def test_volume_names_skips_header_and_rule():
    assert volume_names(KVM_HOST["vol-list"]) == ["olab-ubuntu-26.04-20260927.qcow2"]


@pytest.mark.parametrize("text", ["", "\n", " Name   Path\n----------\n"])
def test_volume_names_empty(text):
    assert volume_names(text) == []


def kvm_cfg(lab):
    cfg = load_config()
    return cfg, cfg.provider("kvm")


def test_kvm_pool_path_returns_the_dir(lab):
    cfg, pcfg = kvm_cfg(lab)
    r = FakeRunner(stdout={"ssh": kvm_host()})
    env = {"PATH": "/usr/bin"}
    assert libvirt_host.kvm_pool_path(r, pcfg, cfg, KNOWN, env) == "/var/lib/libvirt/images"
    argv, called_env, _ = r.calls[0]
    assert argv[-6:] == [
        "root@kvm.example.net",
        "virsh",
        "--connect",
        "qemu:///system",
        "pool-dumpxml",
        "default",
    ]
    assert called_env == env


def test_kvm_pool_path_without_xml(lab):
    cfg, pcfg = kvm_cfg(lab)
    r = FakeRunner(stdout={"ssh": "error: failed"})
    with pytest.raises(ConfigError) as exc:
        libvirt_host.kvm_pool_path(r, pcfg, cfg, KNOWN, None)
    assert exc.value.message == "virsh pool-dumpxml default returned no pool XML"
    assert exc.value.path == "providers.kvm.storage_pool"


def test_kvm_pool_path_logical_pool(lab):
    cfg, pcfg = kvm_cfg(lab)
    xml = "<pool type='logical'><target><path>/dev/vg0</path></target></pool>"
    with pytest.raises(ConfigError) as exc:
        libvirt_host.kvm_pool_path(FakeRunner(stdout={"ssh": xml}), pcfg, cfg, KNOWN, None)
    assert exc.value.message == (
        "pool default is type 'logical' with path /dev/vg0, "
        "a dir, fs or netfs pool with a target path is required"
    )
    assert exc.value.path == "providers.kvm.storage_pool"


def test_virsh_quotes_each_argument():
    assert virsh("pool-info", "default") == "virsh --connect qemu:///system pool-info default"
    assert virsh("pool-info", "a; touch /tmp/x") == (
        "virsh --connect qemu:///system pool-info 'a; touch /tmp/x'"
    )
    assert command("ip", "-j", "addr", "show", "br0 x") == "ip -j addr show 'br0 x'"


@pytest.mark.parametrize(
    ("uri", "connect"),
    [
        ("qemu+ssh://root@kvm.example.net/system", "qemu:///system"),
        ("qemu:///system", "qemu:///system"),
        ("qemu+ssh://root@kvm.example.net/session", "qemu:///session"),
        ("qemu:///session", "qemu:///session"),
        ("qemu+ssh://root@kvm.example.net/session?keyfile=/k", "qemu:///session"),
        (None, "qemu:///system"),
        ("", "qemu:///system"),
    ],
)
def test_connect_uri_follows_the_uri_path(uri, connect):
    assert connect_uri(uri) == connect


def test_virsh_connects_to_the_session_for_a_session_uri():
    assert virsh("version", uri="qemu:///session") == "virsh --connect qemu:///session version"
    assert virsh("version", uri="qemu+ssh://root@kvm.example.net/system") == (
        "virsh --connect qemu:///system version"
    )


def test_kvm_pool_path_follows_a_session_uri(lab):
    cfg, pcfg = kvm_cfg(lab)
    pcfg = dataclasses.replace(pcfg, uri="qemu+ssh://root@kvm.example.net/session")
    r = FakeRunner(stdout={"ssh": kvm_host()})
    libvirt_host.kvm_pool_path(r, pcfg, cfg, KNOWN, None)
    assert r.calls[0][0][-4:-2] == ["--connect", "qemu:///session"]


def test_kvm_pool_path_quotes_the_pool_name(lab):
    cfg, pcfg = kvm_cfg(lab)
    pcfg = dataclasses.replace(pcfg, storage_pool="a; touch /tmp/x")
    r = FakeRunner(stdout={"ssh": kvm_host()})
    libvirt_host.kvm_pool_path(r, pcfg, cfg, KNOWN, None)
    assert r.calls[0][0][-1] == "'a; touch /tmp/x'"


def test_default_gateway_reads_the_first_route():
    assert default_gateway(KVM_HOST["route show"]) == "198.51.100.1"


@pytest.mark.parametrize("text", ["", "[]", "not json", '[{"dst": "default"}]', "{}"])
def test_default_gateway_absent_or_malformed_is_none(text):
    assert default_gateway(text) is None
