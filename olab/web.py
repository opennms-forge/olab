# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Serve olab's local pages: the lab view, the setup wizard and the stack editor."""

from __future__ import annotations

import dataclasses
import ipaddress
import json
import os
import socket
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# olab requires Python >= 3.12, so the Python 3.7 compatibility rule does not apply.
# nosemgrep: python.lang.compatibility.python37.python37-compatibility-importlib2
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from olab import compose, editor, setup
from olab.checks import (
    DEFAULT_PASSWORD_ENV,
    check_step,
    choices,
    find_image,
    find_template,
    provider_of,
    steps_for,
)
from olab.config import Config, ConfigError, ProviderConfig, load_config
from olab.image import BASE_IMAGE
from olab.monitoring import OPENNMS_PASSWORD, OPENNMS_USER
from olab.proxmox import ApiError
from olab.run import Runner, SubprocessRunner
from olab.secrets import FILE as SECRETS
from olab.spec import SpecError
from olab.state import known_hosts
from olab.tofu import ADMIN_USER, TFVARS

ALLOCATION = "allocation.json"
ENDPOINTS = "endpoints.json"
DEPLOYMENT_TFVARS = f"tofu/{TFVARS}"
DEFAULT_PORT = 8480
API = "/api/deployments"
SETUP_API = "/api/setup"
EDITOR_API = "/api/editor"
DEFAULT_TOKEN_ENV = setup.DEFAULT_TOKEN_ENV
# The providers whose API olab web sends a secret to: the config key naming the server
# the secret is bound to, the key naming its variable, and that variable's default.
SECRET_KEYS = {
    "proxmox": ("endpoint", "api_token_env", DEFAULT_TOKEN_ENV),
    "vmware": ("server", "password_env", DEFAULT_PASSWORD_ENV),
}
MAX_BODY = 1024 * 1024

# The apps a lab publishes, in table order, by their URL path.
APP_NAMES = {
    "opennms": "OpenNMS",
    "grafana": "Grafana",
    "prometheus": "Prometheus",
    "pyroscope": "Pyroscope",
    "nl6": "nl6",
    "kafka": "Kafka UI",
    "pgadmin": "pgAdmin",
}
# Where each app's password comes from: a fixed value, or a key in the secrets file.
# The page fetches a password only when asked, so the model never carries one.
PASSWORDS = {
    "opennms": ("fixed", OPENNMS_PASSWORD),
    "grafana": ("secret", "grafana_admin_password"),
    "pgadmin": ("secret", "pgadmin_admin_password"),
}


class UnreadableError(Exception):
    """A deployment's allocation file is missing or unreadable."""


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _ssh(jump_host: str | None, user: str, address: str, key: str | None = None) -> str | None:
    """The ssh line for a VM. `key` is the config's private key, which the VMs trust."""
    if not jump_host:
        return None
    identity = f"-i {key} " if key else ""
    return f"ssh {identity}-J {jump_host} {user}@{address}"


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


def _apps(components: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The lab's web apps and where they are published.

    A gateway or monitoring VM publishes the URLs. Without either, the endpoints record
    a URL on each component that answers on its mgmt address (the Core, nl6).
    """
    published = [c for c in components.values() if c.get("urls")]
    entry = next((c for c in published if c.get("kind") in ("gateway", "monitoring")), None)
    if entry is None:
        urls = {p: u for c in published for p, u in c["urls"].items()}
        via = {"kind": "mgmt", "address": None}
    else:
        urls = entry["urls"]
        kind = "gateway" if entry.get("kind") == "gateway" else "monitor"
        via = {"kind": kind, "address": urlsplit(next(iter(urls.values()))).hostname}
    # The monitor entry records the login names, in a gateway lab too.
    logins = {"opennms": OPENNMS_USER}
    for c in components.values():
        logins.update(c.get("logins") or {})
    order = list(APP_NAMES)
    paths = sorted(urls, key=lambda p: order.index(p) if p in order else len(order))
    apps = [
        {
            "id": p,
            "name": APP_NAMES.get(p, p),
            "url": urls[p],
            "user": logins.get(p),
            "password": p in PASSWORDS,
        }
        for p in paths
    ]
    return via, apps


def app_password(d: Path, app: str) -> str | None:
    """Return the password for `app` in the deployment in `d`, or None when there is none."""
    source = PASSWORDS.get(app)
    if source is None:
        return None
    how, value = source
    if how == "fixed":
        return value
    secrets = _read(d / SECRETS)
    found = secrets.get(value) if isinstance(secrets, dict) else None
    return found if isinstance(found, str) else None


def build_model(
    d: Path, provider_cfg: ProviderConfig | None, ssh_key: str | None = None
) -> dict[str, Any]:
    """Return the page model for the deployment in `d`.

    A missing or unreadable endpoints or tfvars file is listed in `missing` and its values
    are None. An unreadable allocation raises UnreadableError. `ssh_key` is the config's
    private key path; the VM ssh lines carry it, because the VMs trust that key only.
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
    # The sizes come from what the provider was given: the tfvars of a VM lab, the
    # rendered Compose project of a compose lab.
    if provider == "compose":
        sizes = compose.node_sizes(d)
        if sizes is None:
            missing.append(compose.PROJECT_FILE)
            sizes = {}
    else:
        tfvars = _read(d / DEPLOYMENT_TFVARS)
        if not isinstance(tfvars, dict):
            missing.append(DEPLOYMENT_TFVARS)
            tfvars = {}
        sizes = tfvars.get("nodes") or {}

    jump_host = endpoints.get("jump_host")
    components = endpoints.get("components") or {}
    outside = {
        h.get("name"): h["outside"]
        for c in components.values()
        for h in c.get("hosts") or []
        if h.get("outside")
    }
    vms = []
    for n in nodes:
        comp = components.get(n.get("component")) or {}
        size = sizes.get(n.get("key")) or {}
        mgmt = n.get("mgmt")
        out = outside.get(n.get("hostname"))
        ssh = _ssh(jump_host, ADMIN_USER, mgmt, ssh_key) if mgmt else None
        if out:
            identity = f"-i {ssh_key} " if ssh_key else ""
            ssh = f"ssh {identity}{ADMIN_USER}@{out}"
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
    apps_via, apps = _apps(components)
    # The compose provider has no mgmt network.
    mgmt_net = provider_cfg.mgmt if provider_cfg else None
    cidr = isolated["cidr"] if isolated else str(mgmt_net.cidr) if mgmt_net else None
    return {
        "deployment": alloc.get("deployment", d.name),
        "provider": provider,
        "jump_host": jump_host,
        "mgmt": {"cidr": cidr},
        "outside": _outside_rail(provider_cfg) if outside else None,
        "networks": networks,
        "vms": vms,
        "external": external,
        "apps_via": apps_via,
        "apps": apps,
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


def _config() -> Config | None:
    try:
        return load_config()
    except ConfigError:
        return None


# The pages by their URL path. The navbar in shell.html links to each.
PAGES = {"/": "web.html", "/editor": "editor.html", "/setup": "setup.html"}


def _page(path: str) -> bytes:
    """The page at the URL `path`, with the shared header and the navbar that marks it."""
    static = resources.files("olab").joinpath("static")
    shell = static.joinpath("shell.html").read_text(encoding="utf-8")
    shell = shell.replace(f'<a href="{path}">', f'<a href="{path}" aria-current="page">')
    page = static.joinpath(PAGES[path]).read_text(encoding="utf-8")
    return page.replace("<body>\n", f"<body>\n{shell}", 1).encode()


def _value(raw: Any, provider: str, key: str) -> Any:
    """What `raw` holds at providers.<provider>.<key>, or None."""
    providers = raw.get("providers") if isinstance(raw, dict) else None
    section = providers.get(provider) if isinstance(providers, dict) else None
    return section.get(key) if isinstance(section, dict) else None


def _secret_names(raw: Any) -> set[str]:
    """The default secret variables and every one the config names."""
    names = {default for _, _, default in SECRET_KEYS.values()}
    for provider, (_, env_key, _) in SECRET_KEYS.items():
        if isinstance(name := _value(raw, provider, env_key), str) and name:
            names.add(name)
    return names


def _provider(raw: Any) -> str:
    """The provider the wizard configures in `raw`, Proxmox when it names none."""
    return provider_of(raw) or "proxmox"


def _same_endpoint(a: Any, b: Any) -> bool:
    return isinstance(a, str) and isinstance(b, str) and a.rstrip("/") == b.rstrip("/")


def _env_without(names: set[str]) -> dict[str, str]:
    """The inherited environment without any of the secret variables in `names`."""
    return {k: v for k, v in os.environ.items() if k not in names}


def trusted_host(header: str | None) -> bool:
    """Whether a request's Host header names olab web rather than some other site.

    A page on another domain that re-resolves to this address (DNS rebinding) sends its own
    host name, and could otherwise read the deployments and their passwords. IP literals,
    localhost and this machine's host name cannot be rebound by such a page.
    """
    if not header:
        return False
    try:
        name = urlsplit(f"//{header}").hostname
    except ValueError:
        return False
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    return name in ("localhost", socket.gethostname().lower())


class Handler(BaseHTTPRequestHandler):
    server: WebServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send(self, status: int, body: bytes, ctype: str, filename: str | None = None) -> None:
        """Answer with `body`, as a download when it has a `filename`."""
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def _error(self, status: int, message: Any) -> None:
        self._json({"error": message}, status)

    def _not_found(self) -> None:
        self._send(HTTPStatus.NOT_FOUND, b"not found\n", "text/plain; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        if not trusted_host(self.headers.get("Host")):
            self._send(
                HTTPStatus.FORBIDDEN, b"unexpected Host header\n", "text/plain; charset=utf-8"
            )
            return
        path = urlsplit(self.path).path
        root = self.server.root
        if path in PAGES:
            self._send(HTTPStatus.OK, _page(path), "text/html; charset=utf-8")
        elif path == EDITOR_API:
            self._json(editor.form())
        elif path == SETUP_API:
            srv = self.server
            state = setup.current(srv.config)
            provider = _provider(state["raw"])
            extra = {
                "path": str(srv.config),
                "token_set": bool(srv.token),
                "token_endpoint": srv.token_endpoint,
                "secret_set": bool(srv.secret),
                "secret_server": srv.secret_server,
                "secret_provider": srv.secret_provider,
                "image_name": BASE_IMAGE.name,
                "provider": provider,
                "steps": list(steps_for(provider)),
            }
            self._json(state | extra)
        elif path == API:
            self._json(list_deployments(root))
        elif path.startswith(API + "/"):
            name, _, rest = unquote(path[len(API) + 1 :]).partition("/")
            d = deployment_path(root, name)
            if d is None:
                self._not_found()
                return
            if rest:
                what, _, app = rest.partition("/")
                password = app_password(d, app) if what == "password" else None
                if password is None:
                    self._not_found()
                    return
                self._json({"password": password})
                return
            alloc = _read(d / ALLOCATION)
            provider = alloc.get("provider") if isinstance(alloc, dict) else None
            try:
                cfg = _config()
                pcfg = cfg.providers.get(provider) if cfg and provider else None
                model = build_model(d, pcfg, str(cfg.ssh_private_key) if cfg else None)
            except UnreadableError:
                self._not_found()
                return
            self._json(model)
        else:
            self._not_found()

    def _body(self) -> dict | None:
        """Read the JSON object a POST carries, or answer with an error and return None."""
        ctype = self.headers.get("Content-Type") or ""
        if not ctype.startswith("application/json"):
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Content-Type must be application/json")
            return None
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length > MAX_BODY:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body is larger than 1 MiB")
            return None
        try:
            body = json.loads(self.rfile.read(length)) if length > 0 else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self._error(HTTPStatus.BAD_REQUEST, "body must be a JSON object")
            return None
        return body

    def do_POST(self) -> None:  # noqa: N802
        if not trusted_host(self.headers.get("Host")):
            return self._error(HTTPStatus.FORBIDDEN, "unexpected Host header")
        path = urlsplit(self.path).path
        try:
            if path.startswith(EDITOR_API + "/"):
                return self._editor_post(path[len(EDITOR_API) + 1 :])
            return self._setup_post(path)
        except Exception as exc:
            # The type and route only: a message or body could carry the secret.
            print(f"olab web: {type(exc).__name__} in POST {path}", file=sys.stderr, flush=True)
            return self._error(
                HTTPStatus.INTERNAL_SERVER_ERROR, "internal error, see the olab web terminal"
            )

    def _editor_post(self, what: str) -> None:
        if what not in ("preview", "archive", "spec"):
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        choices = self._body()
        if choices is None:
            return None
        try:
            if what == "preview":
                texts = {"compose": editor.preview(choices), "spec": editor.spec_file(choices)}
                return self._json(texts)
            # The name is safe in a header once the editor has accepted it.
            if what == "spec":
                text = editor.spec_file(choices).encode()
                return self._send(HTTPStatus.OK, text, "application/yaml", f"{choices['name']}.yml")
            stack = editor.archive(choices)
            return self._send(HTTPStatus.OK, stack, "application/gzip", f"{choices['name']}.tar.gz")
        except SpecError as exc:
            return self._error(
                HTTPStatus.UNPROCESSABLE_ENTITY, {"path": exc.path, "message": exc.message}
            )

    def _secret_for(self, provider: str, server: Any) -> str | None:
        """The held secret, only for the provider and server it was given for.

        A page cannot send it on to another host. `server` is the Proxmox endpoint or
        the vCenter server the request names.
        """
        srv = self.server
        if provider != srv.secret_provider or not _same_endpoint(server, srv.secret_server):
            return None
        return srv.secret

    def _token_for(self, endpoint: Any) -> str | None:
        """The held Proxmox token, only for the endpoint it was given for."""
        return self._secret_for("proxmox", endpoint)

    def _setup_post(self, path: str) -> None:
        if not path.startswith(SETUP_API + "/"):
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        what = path[len(SETUP_API) + 1 :]
        if what not in ("token", "check", "choices", "save", "template", "image", "rehearse"):
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        body = self._body()
        if body is None:
            return None
        srv = self.server
        if what == "token":
            # The Proxmox page sends token, api_token_env and endpoint.
            secret = body.get("secret") or body.get("token")
            name = body.get("secret_env") or body.get("api_token_env")
            server = body.get("server") or body.get("endpoint")
            kind = body.get("provider", "proxmox")
            if not isinstance(kind, str) or kind not in SECRET_KEYS:
                return self._error(HTTPStatus.BAD_REQUEST, "provider must be proxmox or vmware")
            if not all(isinstance(v, str) and v for v in (secret, name, server)):
                return self._error(
                    HTTPStatus.BAD_REQUEST, "secret, secret_env and server are required"
                )
            srv.secret, srv.secret_env, srv.secret_server = secret, name, server
            srv.secret_provider = kind
            srv.secret_names.add(name)
            srv.env = _env_without(srv.secret_names)
            return self._json({"ok": True})
        # The page names the provider it edits, which need not be the config's default.
        provider = body.get("provider")
        if provider is not None and not (isinstance(provider, str) and steps_for(provider)):
            return self._error(HTTPStatus.BAD_REQUEST, f"unknown provider {provider}")
        if what == "rehearse":
            try:
                cfg = load_config(srv.config)
                names = list(cfg.providers)
                name = provider or cfg.default_provider or (names[0] if len(names) == 1 else None)
                pcfg = cfg.provider(name) if name else None
            except ConfigError:
                pcfg = None
            if pcfg is None:
                return self._error(HTTPStatus.CONFLICT, "save the config first")
            secret = None
            if pcfg.name in SECRET_KEYS:
                # tofu sends the secret to the saved endpoint or server.
                server = getattr(pcfg, SECRET_KEYS[pcfg.name][0])
                if (secret := self._secret_for(pcfg.name, server)) is None:
                    what = "token" if pcfg.name == "proxmox" else "password"
                    return self._error(HTTPStatus.CONFLICT, f"paste the {what} first")
            result = setup.rehearse(cfg, pcfg, secret, srv.runner, srv.env)
            return self._json(dataclasses.asdict(result))
        raw = body.get("raw")
        if not isinstance(raw, dict):
            return self._error(HTTPStatus.BAD_REQUEST, "raw must be a JSON object")
        provider = provider or _provider(raw)
        # KVM reaches its host over ssh; no secret goes anywhere for it.
        token = None
        if provider in SECRET_KEYS:
            token = self._secret_for(provider, _value(raw, provider, SECRET_KEYS[provider][0]))
        if what in ("check", "choices"):
            step = body.get("step")
            if step not in steps_for(provider):
                return self._error(HTTPStatus.BAD_REQUEST, f"unknown step {step}")
        if what == "check":
            results = check_step(
                step, raw, token, srv.runner, srv.known_hosts, env=srv.env, provider=provider
            )
            return self._json({"results": [dataclasses.asdict(r) for r in results]})
        if what == "choices":
            try:
                found = choices(step, raw, token, srv.runner, srv.known_hosts, srv.env, provider)
                return self._json(found)
            except ApiError as exc:
                return self._json({"error": str(exc)})
        if what == "template":
            if provider not in SECRET_KEYS:
                return self._error(
                    HTTPStatus.BAD_REQUEST, "template applies to Proxmox and vSphere"
                )
            return self._json(find_template(raw, token, provider=provider))
        if what == "image":
            if provider != "kvm":
                return self._error(HTTPStatus.BAD_REQUEST, "image applies to KVM")
            return self._json(find_image(raw, srv.runner, srv.known_hosts, srv.env))
        if body.get("dry_run"):
            return self._json(setup.plan_save(srv.config, raw))
        try:
            return self._json(setup.save(srv.config, raw))
        except ConfigError as exc:
            return self._error(
                HTTPStatus.UNPROCESSABLE_ENTITY, {"path": exc.path, "message": exc.message}
            )


class WebServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        bind: str,
        port: int,
        root: Path,
        runner: Runner | None = None,
        config: Path | None = None,
    ) -> None:
        self.root = root
        self.runner = runner or SubprocessRunner()
        self.config = config or setup.config_file()
        raw = setup.current(self.config)["raw"]
        # The secret of the config's provider, bound to the server the config names.
        # Without one, the first other provider with a secret, Proxmox first.
        # A pasted secret replaces it, bound to its own provider and server.
        self.secret: str | None = None
        self.secret_env: str | None = None
        self.secret_server: str | None = None
        self.secret_provider: str | None = None
        default_provider = _provider(raw)
        for provider in sorted(SECRET_KEYS, key=lambda p: p != default_provider):
            server_key, env_key, default = SECRET_KEYS[provider]
            server, name = _value(raw, provider, server_key), _value(raw, provider, env_key)
            name = name if isinstance(name, str) and name else default
            secret = os.environ.get(name)
            if secret and isinstance(server, str) and server:
                self.secret, self.secret_env = secret, name
                self.secret_server, self.secret_provider = server, provider
                break
        # Every secret variable name seen, so none returns to the ssh environment.
        self.secret_names = _secret_names(raw)
        self.env = _env_without(self.secret_names)
        self.known_hosts = known_hosts()
        super().__init__((bind, port), Handler)

    # The Proxmox names of the held secret, for the code and tests that use them.
    @property
    def token(self) -> str | None:
        return self.secret

    @property
    def token_env(self) -> str | None:
        return self.secret_env

    @property
    def token_endpoint(self) -> str | None:
        return self.secret_server
