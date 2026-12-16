# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Render the endpoints file that tells a user where everything is."""

from __future__ import annotations

import json
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any

import yaml

import olab
from olab.allocate import Allocation
from olab.config import ProviderConfig
from olab.files import write_atomic
from olab.inventory import lab_jump_host
from olab.monitoring import optional_apps
from olab.spec import Spec, gateway_component, monitoring_component, routed_cidr

# Paths the lab's proxy serves, and the kind each needs.
# "monitoring" paths need the monitoring VM, which serves them.
# kafka and pgadmin follow, when the monitoring VM serves them (see optional_apps).
_URLS = {
    "grafana": "monitoring",
    "prometheus": "monitoring",
    "pyroscope": "monitoring",
    "opennms": "opennms-core",
    "nl6": "nl6",
}


# Login names on the monitoring VM. The passwords are in the deployment's secrets file.
# PGADMIN_EMAIL must match olab_monitoring_pgadmin_email in the role defaults.
GRAFANA_USER = "admin"
PGADMIN_EMAIL = "admin@olab.lab"


def _urls(spec: Spec, apps: list[str], address: str | IPv4Address) -> dict[str, str]:
    kinds = {c.kind.name for c in spec.components.values()}
    paths = [p for p, k in _URLS.items() if k in kinds] + apps
    return {p: f"https://{address}/{p}/" for p in paths}


def envelope(
    spec: Spec,
    alloc: Allocation,
    components: dict[str, Any],
    *,
    jump_host: str | None = None,
    external: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The endpoints file of any lab around its `components` entries.

    Every provider's endpoints go through here, so `olab show`, the summary and
    `olab web` find the same top-level keys in each. `jump_host` is the SSH jump host
    of the lab's hosts, None when they are reached directly; `external` holds the
    spec's external hosts.
    """
    return {
        "olab": olab.__version__,
        "deployment": spec.name,
        "provider": alloc.provider,
        # What the lab asked for. olab refuses to bring up a measurement lab it cannot
        # hold still, so the mark also says what was applied; nothing is read back from
        # the hypervisor after the fact.
        "measurement": alloc.measurement,
        "jump_host": jump_host,
        "components": components,
        "external": external or {},
    }


def build_endpoints(
    spec: Spec,
    alloc: Allocation,
    provider_cfg: ProviderConfig,
    outside: IPv4Address | None = None,
) -> dict[str, Any]:
    gateway = gateway_component(spec) if outside else None
    monitor = monitoring_component(spec)
    apps = optional_apps(spec, alloc)
    # Without a gateway or monitor, OpenNMS answers on the first Core's mgmt address.
    # A gateway lab whose outside address is unknown still has a front end.
    core = None
    if gateway_component(spec) is None and monitor is None:
        core = next(
            (c.name for c in spec.components.values() if c.kind.name == "opennms-core"), None
        )
    components: dict[str, Any] = {}
    for name, comp in spec.components.items():
        is_gateway = gateway is not None and name == gateway.name
        hosts = []
        for n in alloc.nodes:
            if n.component != name:
                continue
            host = {
                "name": n.hostname,
                "mgmt": str(n.mgmt),
                "networks": {k: str(v) for k, v in n.internal.items()},
            }
            if is_gateway:
                host["outside"] = str(outside)
            hosts.append(host)
        entry: dict[str, Any] = {
            "kind": comp.kind.name,
            "version": comp.version,
            "hosts": hosts,
            "ports": dict(comp.kind.ports),
        }
        cidr = routed_cidr(comp)
        if cidr is not None:
            entry["sim_network"] = cidr
        if is_gateway:
            entry["urls"] = _urls(spec, apps, outside)
        elif monitor is not None and name == monitor.name:
            # The monitor is the entry point only when the lab has no gateway.
            if gateway is None:
                entry["urls"] = _urls(spec, apps, hosts[0]["mgmt"])
            entry["logins"] = {"grafana": GRAFANA_USER}
            if "pgadmin" in apps:
                entry["logins"]["pgadmin"] = PGADMIN_EMAIL
        elif name == core and hosts:
            port = comp.kind.ports["web"]
            entry["urls"] = {"opennms": f"https://{hosts[0]['mgmt']}:{port}/opennms/"}
        elif core is not None and comp.kind.name == "nl6" and hosts:
            # Without a gateway or monitor, nl6 answers on its own mgmt address (#226).
            port = comp.kind.ports["api"]
            entry["urls"] = {"nl6": f"http://{hosts[0]['mgmt']}:{port}/"}
        components[name] = entry
    external = {}
    for n, e in spec.external.items():
        external[n] = {"address": e.address, "user": e.user, "groups": list(e.groups)}
        if outside:
            external[n]["jump_host"] = provider_cfg.jump_host
    out = envelope(
        spec,
        alloc,
        components,
        jump_host=lab_jump_host(provider_cfg, outside),
        external=external,
    )
    # The host a measurement lab is pinned to. `host` is set on the vSphere provider
    # alone: it is the one provider that would otherwise move the VMs.
    if alloc.measurement and provider_cfg.host:
        out["measurement_host"] = provider_cfg.host
    return out


def write_endpoints(data: dict[str, Any], dir: Path) -> None:
    dir = Path(dir)
    dir.mkdir(parents=True, exist_ok=True)
    write_atomic(dir / "endpoints.json", json.dumps(data, indent=2) + "\n")
    write_atomic(dir / "endpoints.yml", yaml.safe_dump(data, sort_keys=False))
