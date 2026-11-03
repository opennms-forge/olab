# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Render the endpoints file that tells a user where everything is."""

from __future__ import annotations

import json
import os
import tempfile
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any

import yaml

import olab
from olab.allocate import Allocation
from olab.config import ProviderConfig
from olab.inventory import lab_jump_host
from olab.spec import Spec, monitoring_component
from olab.wiring import _routed_cidr

# Paths the monitoring VM's proxy serves, and the kind each needs; None is always there.
_URLS = {
    "grafana": None,
    "prometheus": None,
    "pyroscope": None,
    "opennms": "opennms-core",
    "nl6": "nl6",
    "kafka": "kafka",
    "pgadmin": "postgresql",
}


# Login names on the monitoring VM. The passwords are in the deployment's secrets file.
# PGADMIN_EMAIL must match olab_monitoring_pgadmin_email in the role defaults.
GRAFANA_USER = "admin"
PGADMIN_EMAIL = "admin@olab.lab"


def _urls(spec: Spec, outside: IPv4Address) -> dict[str, str]:
    kinds = {c.kind.name for c in spec.components.values()}
    return {p: f"https://{outside}/{p}/" for p, k in _URLS.items() if k is None or k in kinds}


def build_endpoints(
    spec: Spec,
    alloc: Allocation,
    provider_cfg: ProviderConfig,
    outside: IPv4Address | None = None,
) -> dict[str, Any]:
    monitor = monitoring_component(spec) if outside else None
    components: dict[str, Any] = {}
    for name, comp in spec.components.items():
        is_monitor = monitor is not None and name == monitor.name
        hosts = []
        for n in alloc.nodes:
            if n.component != name:
                continue
            host = {
                "name": n.hostname,
                "mgmt": str(n.mgmt),
                "networks": {k: str(v) for k, v in n.internal.items()},
            }
            if is_monitor:
                host["outside"] = str(outside)
            hosts.append(host)
        entry: dict[str, Any] = {
            "kind": comp.kind.name,
            "version": comp.version,
            "hosts": hosts,
            "ports": dict(comp.kind.ports),
        }
        cidr = _routed_cidr(comp)
        if cidr is not None:
            entry["sim_network"] = cidr
        if is_monitor:
            entry["urls"] = _urls(spec, outside)
            entry["logins"] = {"grafana": GRAFANA_USER}
            if "pgadmin" in entry["urls"]:
                entry["logins"]["pgadmin"] = PGADMIN_EMAIL
        components[name] = entry
    external = {}
    for n, e in spec.external.items():
        external[n] = {"address": e.address, "user": e.user, "groups": list(e.groups)}
        if outside:
            external[n]["jump_host"] = provider_cfg.jump_host
    return {
        "olab": olab.__version__,
        "deployment": spec.name,
        "provider": alloc.provider,
        "jump_host": lab_jump_host(provider_cfg, outside),
        "components": components,
        "external": external,
    }


def _atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_endpoints(data: dict[str, Any], dir: Path) -> None:
    dir = Path(dir)
    dir.mkdir(parents=True, exist_ok=True)
    _atomic(dir / "endpoints.json", json.dumps(data, indent=2) + "\n")
    _atomic(dir / "endpoints.yml", yaml.safe_dump(data, sort_keys=False))
