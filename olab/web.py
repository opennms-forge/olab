# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Serve a page that draws a deployment from olab's state files."""

from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# olab requires Python >= 3.12, so the Python 3.7 compatibility rule does not apply.
# nosemgrep: python.lang.compatibility.python37.python37-compatibility-importlib2
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from olab.config import ConfigError, ProviderConfig, load_config
from olab.tofu import ADMIN_USER

ALLOCATION = "allocation.json"
ENDPOINTS = "endpoints.json"
TFVARS = "tofu/olab.auto.tfvars.json"
DEFAULT_PORT = 8480
API = "/api/deployments"


class UnreadableError(Exception):
    """A deployment's allocation file is missing or unreadable."""


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _ssh(jump_host: str | None, user: str, address: str) -> str | None:
    if not jump_host:
        return None
    return f"ssh -J {jump_host} {user}@{address}"


def _gib(mib: Any) -> int | float | None:
    if not isinstance(mib, int):
        return None
    return mib // 1024 if mib % 1024 == 0 else round(mib / 1024, 1)


def _outside_rail(provider_cfg: ProviderConfig | None) -> dict[str, Any]:
    """The outside network as the provider config names it; its address range is not known."""
    out = provider_cfg.outside if provider_cfg else None
    if out is None:
        return {"name": None, "vlan": None}
    return {"name": out.bridge or out.network or out.portgroup, "vlan": out.vlan}


def build_model(d: Path, provider_cfg: ProviderConfig | None) -> dict[str, Any]:
    """Return the page model for the deployment in `d`.

    A missing or unreadable endpoints or tfvars file is listed in `missing` and its values
    are None. An unreadable allocation raises UnreadableError.
    """
    alloc = _read(d / ALLOCATION)
    try:
        networks = [
            {"name": n, "cidr": v["cidr"], "vlan": v.get("vlan")}
            for n, v in alloc["networks"].items()
        ]
        # A gateway lab allocates its isolated mgmt network; draw it as the mgmt rail.
        isolated = next((n for n in networks if n["name"] == "mgmt"), None)
        networks = [n for n in networks if n is not isolated]
        nodes = list(alloc["nodes"])
        provider = alloc["provider"]
    except (TypeError, KeyError, AttributeError):
        raise UnreadableError(f"{d / ALLOCATION} is missing or unreadable") from None

    missing = []
    endpoints = _read(d / ENDPOINTS)
    if not isinstance(endpoints, dict):
        missing.append(ENDPOINTS)
        endpoints = {}
    tfvars = _read(d / TFVARS)
    if not isinstance(tfvars, dict):
        missing.append(TFVARS)
        tfvars = {}

    jump_host = endpoints.get("jump_host")
    components = endpoints.get("components") or {}
    outside = {
        h.get("name"): h["outside"]
        for c in components.values()
        for h in c.get("hosts") or []
        if h.get("outside")
    }
    sizes = tfvars.get("nodes") or {}
    vms = []
    for n in nodes:
        comp = components.get(n.get("component")) or {}
        size = sizes.get(n.get("key")) or {}
        mgmt = n.get("mgmt")
        out = outside.get(n.get("hostname"))
        ssh = _ssh(jump_host, ADMIN_USER, mgmt) if mgmt else None
        if out:
            ssh = f"ssh {ADMIN_USER}@{out}"
        vms.append(
            {
                "key": n.get("key"),
                "name": n.get("key"),
                "hostname": n.get("hostname"),
                "component": n.get("component"),
                "kind": comp.get("kind"),
                "version": comp.get("version"),
                "vcpu": size.get("vcpu"),
                "memory_gib": _gib(size.get("memory_mib")),
                "disk_gb": size.get("disk_gb"),
                "mgmt": mgmt,
                "outside": out,
                "networks": dict(n.get("internal") or {}),
                "ports": comp.get("ports") or {},
                "sim_network": comp.get("sim_network"),
                # The gateway is reached directly on its outside address.
                "ssh": ssh,
            }
        )
    external = [
        {
            "name": name,
            "address": e.get("address"),
            "user": e.get("user"),
            # A lab with a monitoring VM records the config jump host for external hosts.
            "ssh": _ssh(
                e.get("jump_host") or jump_host, e.get("user") or "olab", e.get("address") or ""
            ),
        }
        for name, e in (endpoints.get("external") or {}).items()
    ]
    cidr = isolated["cidr"] if isolated else str(provider_cfg.mgmt.cidr) if provider_cfg else None
    return {
        "deployment": alloc.get("deployment", d.name),
        "provider": provider,
        "jump_host": jump_host,
        "mgmt": {"cidr": cidr},
        "outside": _outside_rail(provider_cfg) if outside else None,
        "networks": networks,
        "vms": vms,
        "external": external,
        "missing": missing,
    }


def list_deployments(root: Path) -> list[dict[str, Any]]:
    """Return every deployment under `root` with whether its allocation is readable."""
    base = root / "deployments"
    if not base.is_dir():
        return []
    out = []
    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        try:
            build_model(d, None)
            readable = True
        except UnreadableError:
            readable = False
        out.append({"name": d.name, "readable": readable})
    return out


def deployment_path(root: Path, name: str) -> Path | None:
    """Return the deployment directory for `name`, or None when it is not one."""
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    d = root / "deployments" / name
    return d if d.is_dir() else None


def _provider_cfg(provider: str) -> ProviderConfig | None:
    try:
        return load_config().providers.get(provider)
    except ConfigError:
        return None


def _page() -> bytes:
    return resources.files("olab").joinpath("static/web.html").read_bytes()


class Handler(BaseHTTPRequestHandler):
    server: WebServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: Any) -> None:
        self._send(HTTPStatus.OK, json.dumps(data).encode(), "application/json")

    def _not_found(self) -> None:
        self._send(HTTPStatus.NOT_FOUND, b"not found\n", "text/plain; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        root = self.server.root
        if path == "/":
            self._send(HTTPStatus.OK, _page(), "text/html; charset=utf-8")
        elif path == API:
            self._json(list_deployments(root))
        elif path.startswith(API + "/"):
            d = deployment_path(root, unquote(path[len(API) + 1 :]))
            if d is None:
                return self._not_found()
            alloc = _read(d / ALLOCATION)
            provider = alloc.get("provider") if isinstance(alloc, dict) else None
            try:
                model = build_model(d, _provider_cfg(provider) if provider else None)
            except UnreadableError:
                return self._not_found()
            self._json(model)
        else:
            self._not_found()


class WebServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, bind: str, port: int, root: Path) -> None:
        self.root = root
        super().__init__((bind, port), Handler)
