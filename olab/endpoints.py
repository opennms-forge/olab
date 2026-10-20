# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Render the endpoints file that tells a user where everything is."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

import yaml

import olab
from olab.allocate import Allocation
from olab.config import ProviderConfig
from olab.spec import Spec
from olab.wiring import _routed_cidr


def build_endpoints(spec: Spec, alloc: Allocation, provider_cfg: ProviderConfig) -> dict[str, Any]:
    components: dict[str, Any] = {}
    for name, comp in spec.components.items():
        entry: dict[str, Any] = {
            "kind": comp.kind.name,
            "version": comp.version,
            "hosts": [
                {
                    "name": n.hostname,
                    "mgmt": str(n.mgmt),
                    "networks": {k: str(v) for k, v in n.internal.items()},
                }
                for n in alloc.nodes
                if n.component == name
            ],
            "ports": dict(comp.kind.ports),
        }
        cidr = _routed_cidr(comp)
        if cidr is not None:
            entry["sim_network"] = cidr
        components[name] = entry
    return {
        "olab": olab.__version__,
        "deployment": spec.name,
        "provider": alloc.provider,
        "jump_host": provider_cfg.jump_host,
        "components": components,
        "external": {
            n: {"address": e.address, "user": e.user, "groups": list(e.groups)}
            for n, e in spec.external.items()
        },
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
