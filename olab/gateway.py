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


def gateway_boot(alloc: Allocation, provider: str) -> dict[str, str]:
    """Files the gateway writes on first boot, keyed nft, resolved and sysctl."""
    assert alloc.gateway_address is not None, "not a gateway lab"
    return {
        "nft": _NFT.format(
            cidr=alloc.networks["mgmt"].cidr,
            mgmt=nic_name(provider, 0),
            out=nic_name(provider, 1),
        ),
        "resolved": f"[Resolve]\nDNSStubListenerExtra={alloc.gateway_address}\n",
        "sysctl": "net.ipv4.ip_forward = 1\n",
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
