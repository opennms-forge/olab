# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from olab.proxmox import ApiError, ProxmoxApi


class _Api:
    def __init__(self) -> None:
        self.routes: dict[str, object] = {}
        self.status: dict[str, int] = {}
        self.raw: dict[str, bytes] = {}
        # Paths that answer 401 "No ticket" to a request without an Authorization header.
        self.no_ticket: set[str] = set()
        self.last_headers: dict[str, str] = {}
        self.last_path = ""
        self.url = ""


@pytest.fixture
def api_server():
    state = _Api()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state.last_headers = dict(self.headers)
            state.last_path = self.path
            path = self.path.split("?")[0]
            code = state.status.get(path, 200)
            if path in state.no_ticket and "Authorization" not in self.headers:
                self.send_response(401, "No ticket")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path in state.raw:
                body = state.raw[path]
            else:
                body = json.dumps(state.routes.get(path, {"data": None})).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state
    server.shutdown()
    server.server_close()
    thread.join()


def test_get_returns_data_and_sends_token(api_server):
    api_server.routes["/api2/json/version"] = {"data": {"version": "9.2.2"}}
    api = ProxmoxApi(api_server.url, "olab@pve!t=0000", insecure=False)
    assert api.get("version") == {"version": "9.2.2"}
    assert api_server.last_headers["Authorization"] == "PVEAPIToken=olab@pve!t=0000"


def test_get_without_token_sends_no_header(api_server):
    api_server.routes["/api2/json/version"] = {"data": {"version": "9.2.2"}}
    for token in (None, ""):
        ProxmoxApi(api_server.url, token, insecure=False).get("version")
        assert "Authorization" not in api_server.last_headers


def test_version_needs_the_token(api_server):
    # Proxmox VE 9.2 answers 401 "No ticket" to GET version without an Authorization header.
    api_server.routes["/api2/json/version"] = {"data": {"version": "9.2.2"}}
    api_server.no_ticket.add("/api2/json/version")
    with pytest.raises(ApiError) as e:
        ProxmoxApi(api_server.url, None, insecure=False).get("version")
    assert e.value.status == 401
    api = ProxmoxApi(api_server.url, "olab@pve!t=0000", insecure=False)
    assert api.get("version") == {"version": "9.2.2"}


def test_get_sends_params(api_server):
    api_server.routes["/api2/json/nodes/pve/storage"] = {"data": []}
    api = ProxmoxApi(api_server.url + "/", None, False)
    assert api.get("nodes/pve/storage", {"content": "images"}) == []
    assert api_server.last_path == "/api2/json/nodes/pve/storage?content=images"


def test_401_is_token_rejected(api_server):
    api_server.status["/api2/json/nodes"] = 401
    with pytest.raises(ApiError) as e:
        ProxmoxApi(api_server.url, "x", False).get("nodes")
    assert (e.value.status, str(e.value)) == (401, "token rejected")


def test_403_names_the_path(api_server):
    api_server.status["/api2/json/nodes"] = 403
    with pytest.raises(ApiError) as e:
        ProxmoxApi(api_server.url, "x", False).get("nodes")
    assert (e.value.status, str(e.value)) == (403, "token lacks permission for nodes")


def test_other_status_is_api_error(api_server):
    api_server.status["/api2/json/nodes"] = 500
    with pytest.raises(ApiError) as e:
        ProxmoxApi(api_server.url, "x", False).get("nodes")
    assert e.value.status == 500
    assert str(e.value).startswith("500 ") and str(e.value).endswith(" for nodes")


def test_api_non_json_body_is_api_error(api_server):
    api_server.raw["/api2/json/version"] = b"<html>proxy</html>"
    with pytest.raises(ApiError, match="did not answer with JSON"):
        ProxmoxApi(api_server.url, None, False).get("version")


def test_json_without_data_is_api_error(api_server):
    api_server.routes["/api2/json/version"] = ["nope"]
    with pytest.raises(ApiError, match="did not answer with JSON"):
        ProxmoxApi(api_server.url, None, False).get("version")


def test_connection_refused_is_api_error():
    with pytest.raises(ApiError, match="does not answer"):
        ProxmoxApi("https://127.0.0.1:1/", None, True).get("version")


def test_token_never_appears_in_errors(api_server):
    api_server.status["/api2/json/nodes"] = 500
    with pytest.raises(ApiError) as e:
        ProxmoxApi(api_server.url, "secret-token", False).get("nodes")
    assert "secret-token" not in str(e.value)


@pytest.mark.parametrize(
    "endpoint",
    [
        "pve.example.net:8006",
        "pve.example.net",
        "https://pve.example.net:port/",
        "file:///etc/passwd",
        "ftp://pve.example.net/",
    ],
)
def test_endpoint_that_is_not_a_url_is_an_api_error(endpoint):
    api = ProxmoxApi(endpoint, None, insecure=False)
    with pytest.raises(ApiError) as exc:
        api.get("version")
    assert exc.value.status == 0
    assert str(exc.value) == f"{endpoint.rstrip('/')} is not a URL, use https://<host>:8006/"
