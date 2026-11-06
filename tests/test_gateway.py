# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from pathlib import Path

from olab.allocate import allocate
from olab.gateway import (
    NFT_PATH,
    RESOLVED_PATH,
    SYSCTL_PATH,
    UNIT_PATH,
    gateway_boot,
    gateway_traefik,
)
from olab.nics import nic_name
from olab.spec import load_spec
from olab.wiring import host_vars
from tests.helpers import gateway_spec_file
from tests.test_allocate import _gateway_spec, _pve

MONITORING = Path(__file__).parent / "fixtures" / "core-kafka-monitor.yml"


def gateway_alloc(tmp_path):
    return allocate(_gateway_spec(tmp_path), _pve(), tmp_path)


def _files(tmp_path, provider="proxmox"):
    return {
        f["path"]: f["content"] for f in gateway_boot(gateway_alloc(tmp_path), provider)["files"]
    }


def test_nat_masquerades_mgmt_out_the_outside_nic(tmp_path):
    nft = _files(tmp_path)[NFT_PATH]
    out = nic_name("proxmox", 1)
    assert "table inet olab_gateway" in nft
    assert f'ip saddr 198.18.0.0/24 oifname "{out}" masquerade' in nft


def test_forward_allows_mgmt_out_and_replies_only(tmp_path):
    nft = _files(tmp_path)[NFT_PATH]
    mgmt, out = nic_name("proxmox", 0), nic_name("proxmox", 1)
    assert "type filter hook forward priority 0; policy drop;" in nft
    assert "ct state established,related accept" in nft
    assert f'iifname "{mgmt}" oifname "{out}" accept' in nft
    assert f'iifname "{out}" oifname "{mgmt}" ct state new' not in nft


def test_reload_replaces_only_the_gateway_table(tmp_path):
    nft = _files(tmp_path)[NFT_PATH]
    assert nft.index("delete table inet olab_gateway") < nft.rindex("table inet olab_gateway {")
    assert "flush ruleset" not in nft


def test_dns_listens_on_the_gateway_mgmt_address(tmp_path):
    files = _files(tmp_path)
    assert files[RESOLVED_PATH] == "[Resolve]\nDNSStubListenerExtra=198.18.0.1\n"
    assert files[SYSCTL_PATH] == "net.ipv4.ip_forward = 1\n"


def test_unit_loads_only_the_gateway_table(tmp_path):
    unit = _files(tmp_path)[UNIT_PATH]
    assert "ExecStart=/usr/sbin/nft -f /etc/olab/gateway.nft" in unit
    assert "flush ruleset" not in unit


def test_boot_commands_apply_the_files(tmp_path):
    boot = gateway_boot(gateway_alloc(tmp_path), "proxmox")
    assert boot["packages"] == ["nftables"]
    assert [f["path"] for f in boot["files"]] == [NFT_PATH, RESOLVED_PATH, SYSCTL_PATH, UNIT_PATH]
    assert [" ".join(c) for c in boot["runcmd"]] == [
        "sysctl --system",
        "systemctl daemon-reload",
        "systemctl enable --now olab-gateway.service",
        "systemctl restart systemd-resolved",
    ]


def test_nic_names_follow_the_provider(tmp_path):
    nft = _files(tmp_path, "vmware")[NFT_PATH]
    assert f'"{nic_name("vmware", 0)}"' in nft  # mgmt
    assert f'"{nic_name("vmware", 1)}"' in nft  # outside


def test_gateway_only_lab_routes_opennms_to_the_core(tmp_path):
    spec = _gateway_spec(tmp_path)
    alloc = allocate(spec, _pve(), tmp_path)
    http = gateway_traefik(spec, alloc)["http"]
    core = next(n for n in alloc.nodes if spec.components[n.component].kind.name == "opennms-core")
    assert http["routers"]["opennms"]["service"] == "opennms"
    assert http["services"]["opennms"]["loadBalancer"]["servers"] == [
        {"url": f"https://{core.mgmt}:8443"}
    ]
    assert http["services"]["opennms"]["loadBalancer"]["serversTransport"] == "opennms"
    assert "monitor" not in http["services"]
    assert http["serversTransports"] == {"opennms": {"insecureSkipVerify": True}}
    assert "grafana" not in http["routers"]


def _monitor_lab(tmp_path):
    spec = load_spec(gateway_spec_file(tmp_path, base=MONITORING))
    return spec, allocate(spec, _pve(), tmp_path / "state")


def test_gateway_routes_monitor_apps_to_its_traefik(tmp_path):
    spec, alloc = _monitor_lab(tmp_path)
    http = gateway_traefik(spec, alloc)["http"]
    mon = next(n for n in alloc.nodes if n.component == "monitor")
    for app in ("grafana", "prometheus", "pyroscope", "kafka", "pgadmin"):
        assert http["routers"][app]["service"] == "monitor"
        assert "middlewares" not in http["routers"][app]
    assert http["services"]["monitor"] == {
        "loadBalancer": {"servers": [{"url": f"https://{mon.mgmt}"}], "serversTransport": "monitor"}
    }
    assert http["serversTransports"] == {
        "monitor": {"insecureSkipVerify": True},
        "opennms": {"insecureSkipVerify": True},
    }
    assert list(http["middlewares"]) == ["opensim-strip"]
    assert http["routers"]["opensim"]["middlewares"] == ["opensim-strip"]


def test_gateway_vars(tmp_path):
    spec, alloc = _monitor_lab(tmp_path)
    gw = next(n for n in alloc.nodes if n.component == "gw")
    v = host_vars(spec, alloc)[gw.hostname]
    assert v["olab_gateway_traefik"] == gateway_traefik(spec, alloc)
    assert v["olab_gateway_cn"] == gw.hostname
    assert v["olab_gateway_outside_nic"] == "ens19"
