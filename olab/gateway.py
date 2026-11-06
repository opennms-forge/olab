# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""First-boot config for the gateway node: NAT, forwarding and DNS."""

from __future__ import annotations

from typing import Any

from olab.allocate import Allocation, Node
from olab.monitoring import (
    _monitor_node,
    _nl6_route,
    _opennms_route,
    _router,
    _service,
    optional_apps,
)
from olab.nics import nic_name
from olab.spec import Component, Spec

_NFT = """\
table inet olab_gateway
delete table inet olab_gateway
table inet olab_gateway {{
  chain postrouting {{
    type nat hook postrouting priority 100; policy accept;
    ip saddr {cidr} oifname "{out}" masquerade
  }}
  chain forward {{
    type filter hook forward priority 0; policy drop;
    ct state established,related accept
    iifname "{mgmt}" oifname "{out}" accept
  }}
}}
"""


NFT_PATH = "/etc/olab/gateway.nft"
RESOLVED_PATH = "/etc/systemd/resolved.conf.d/olab-gateway.conf"
SYSCTL_PATH = "/etc/sysctl.d/90-olab-forward.conf"
UNIT_NAME = "olab-gateway.service"
UNIT_PATH = f"/etc/systemd/system/{UNIT_NAME}"

# Reloads olab's nft table on every boot. It loads only that table, which the nft text
# deletes and recreates, and never flushes the ruleset.
_UNIT = f"""\
[Unit]
Description=olab gateway NAT and forward rules
After=nftables.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f {NFT_PATH}

[Install]
WantedBy=multi-user.target
"""


def gateway_boot(alloc: Allocation, provider: str) -> dict[str, Any]:
    """Packages, files and commands that make the gateway route mgmt to outside from first boot.

    cloud-init writes files and installs packages before it runs commands.
    So runcmd can apply the files, and the unit finds nft from the nftables package.
    Every provider root places these as they are.
    """
    assert alloc.gateway_address is not None, "not a gateway lab"
    nft = _NFT.format(
        cidr=alloc.networks["mgmt"].cidr,
        mgmt=nic_name(provider, 0),
        out=nic_name(provider, 1),
    )
    return {
        "packages": ["nftables"],
        "files": [
            {"path": NFT_PATH, "content": nft},
            {
                "path": RESOLVED_PATH,
                "content": f"[Resolve]\nDNSStubListenerExtra={alloc.gateway_address}\n",
            },
            {"path": SYSCTL_PATH, "content": "net.ipv4.ip_forward = 1\n"},
            {"path": UNIT_PATH, "content": _UNIT},
        ],
        "runcmd": [
            ["sysctl", "--system"],
            ["systemctl", "daemon-reload"],
            ["systemctl", "enable", "--now", UNIT_NAME],
            ["systemctl", "restart", "systemd-resolved"],
        ],
    }


def gateway_traefik(spec: Spec, alloc: Allocation) -> dict[str, Any]:
    """Traefik's dynamic config on the gateway.

    OpenNMS and nl6 go straight to their VMs.
    The monitoring VM's apps go to its own Traefik, which sees the same paths.
    """
    routers: dict[str, Any] = {}
    middlewares: dict[str, Any] = {}
    services: dict[str, Any] = {}
    transports: dict[str, Any] = {}
    http: dict[str, Any] = {"routers": routers, "middlewares": middlewares, "services": services}
    _opennms_route(spec, alloc, routers, services, transports)
    _nl6_route(spec, alloc, routers, middlewares, services)
    mon = _monitor_node(spec, alloc)
    if mon is not None:
        for app in ("grafana", "prometheus", "pyroscope", *optional_apps(spec, alloc)):
            routers[app] = _router(f"PathPrefix(`/{app}`)", "monitor")
        services["monitor"] = _service(f"https://{mon.mgmt}")
        services["monitor"]["loadBalancer"]["serversTransport"] = "monitor"
        transports["monitor"] = {"insecureSkipVerify": True}
    if transports:
        http["serversTransports"] = dict(sorted(transports.items()))
    return {"http": http}


def gateway_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    return {
        "olab_gateway_traefik": gateway_traefik(spec, alloc),
        "olab_gateway_cn": node.hostname,
        "olab_gateway_outside_nic": nic_name(alloc.provider, 1),
    }
