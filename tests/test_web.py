# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import dataclasses
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from olab import cli
from olab.config import OutsideNet, load_config
from olab.web import UnreadableError, WebServer, build_model, list_deployments
from tests.helpers import EXAMPLE, ROOT

FIXTURE_STATE = Path(__file__).parent / "fixtures" / "state"
NAME = "core-minion-kafka"


@pytest.fixture
def state(tmp_path):
    """A writable copy of the fixture state root."""
    root = tmp_path / "state"
    shutil.copytree(FIXTURE_STATE, root)
    return root


@pytest.fixture
def dep(state):
    return state / "deployments" / NAME


def _proxmox():
    return load_config(EXAMPLE).provider("proxmox")


def _vm(model, key):
    return next(v for v in model["vms"] if v["key"] == key)


def _edit(path: Path, mutate) -> None:
    data = json.loads(path.read_text())
    mutate(data)
    path.write_text(json.dumps(data))


def test_sizes_come_from_tfvars_with_the_kind_default_disk(dep):
    core = _vm(build_model(dep, _proxmox()), "core")
    # c4-m16 without -d, opennms-core default disk 40 GB.
    assert (core["vcpu"], core["memory_gib"], core["disk_gb"]) == (4, 16, 40)
    assert (core["kind"], core["version"]) == ("opennms-core", "36.0.5")


def test_networks_keep_allocation_order_with_vlan(dep):
    nets = build_model(dep, _proxmox())["networks"]
    assert nets[0] == {"name": "db", "cidr": "198.18.0.0/24", "vlan": 3000}
    assert [n["name"] for n in nets] == ["db", "msgbus", "sim"]


def test_network_without_vlan(dep):
    _edit(dep / "allocation.json", lambda d: d["networks"]["sim"].update(vlan=None))
    sim = build_model(dep, _proxmox())["networks"][2]
    assert sim == {"name": "sim", "cidr": "198.18.2.0/24", "vlan": None}


def test_vm_on_two_networks(dep):
    core = _vm(build_model(dep, _proxmox()), "core")
    assert core["networks"] == {"db": "198.18.0.10", "msgbus": "198.18.1.10"}
    assert core["mgmt"] == "192.0.2.100"


def test_ports_and_sim_network(dep):
    model = build_model(dep, _proxmox())
    assert _vm(model, "core")["ports"] == {"web": 8443}
    assert _vm(model, "nl6")["sim_network"]
    assert _vm(model, "core")["sim_network"] is None


def test_ssh_line_uses_jump_host_verbatim(dep):
    core = _vm(build_model(dep, _proxmox()), "core")
    assert core["ssh"] == "ssh -J root@pve.example.net olab@192.0.2.100"


def test_external_host_uses_its_own_user(dep):
    ext = build_model(dep, _proxmox())["external"]
    assert ext == [
        {
            "name": "loadgen",
            "address": "192.0.2.50",
            "user": "ubuntu",
            "ssh": "ssh -J root@pve.example.net ubuntu@192.0.2.50",
        }
    ]


def test_web_external_uses_own_jump_host(dep):
    def lab_jump(d):
        d["jump_host"] = "olab@203.0.113.77"
        d["external"]["loadgen"]["jump_host"] = "root@pve.example.net"

    _edit(dep / "endpoints.json", lab_jump)
    model = build_model(dep, _proxmox())
    assert model["external"][0]["ssh"] == "ssh -J root@pve.example.net ubuntu@192.0.2.50"
    assert _vm(model, "core")["ssh"] == "ssh -J olab@203.0.113.77 olab@192.0.2.100"


def test_mgmt_cidr_from_provider_config(dep):
    assert build_model(dep, _proxmox())["mgmt"] == {"cidr": "192.0.2.0/24"}
    assert build_model(dep, None)["mgmt"] == {"cidr": None}


def test_missing_endpoints(dep):
    (dep / "endpoints.json").unlink()
    model = build_model(dep, None)
    core = _vm(model, "core")
    assert model["missing"] == ["endpoints.json"]
    assert (core["kind"], core["ssh"], model["jump_host"]) == (None, None, None)
    assert core["vcpu"] == 4
    assert model["networks"]


def test_unreadable_tfvars(dep):
    (dep / "tofu" / "olab.auto.tfvars.json").write_text("{not json")
    model = build_model(dep, None)
    assert model["missing"] == ["tofu/olab.auto.tfvars.json"]
    assert _vm(model, "core")["vcpu"] is None
    assert _vm(model, "core")["kind"] == "opennms-core"


def test_unreadable_allocation_raises(dep):
    (dep / "allocation.json").write_text("[]")
    with pytest.raises(UnreadableError):
        build_model(dep, None)


def test_list_deployments(state):
    assert list_deployments(state) == [{"name": NAME, "readable": True}]
    (state / "deployments" / "broken").mkdir()
    assert list_deployments(state) == [
        {"name": "broken", "readable": False},
        {"name": NAME, "readable": True},
    ]


def test_list_deployments_empty_and_absent(tmp_path):
    assert list_deployments(tmp_path / "nothing") == []
    (tmp_path / "deployments").mkdir()
    assert list_deployments(tmp_path) == []


@pytest.fixture
def server(state, monkeypatch):
    monkeypatch.setenv("OLAB_CONFIG", str(EXAMPLE))
    srv = WebServer("127.0.0.1", 0, state)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _get(url):
    with urllib.request.urlopen(url) as r:
        return r.status, r.headers, r.read()


def _status(url):
    try:
        return _get(url)[0]
    except urllib.error.HTTPError as e:
        return e.code


def test_server_page(server):
    status, headers, body = _get(server + "/")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    assert headers["Cache-Control"] == "no-store"
    assert b"<title>" in body


def test_server_list_and_model(server):
    _, _, body = _get(server + "/api/deployments")
    assert json.loads(body) == [{"name": NAME, "readable": True}]
    _, _, body = _get(f"{server}/api/deployments/{NAME}")
    model = json.loads(body)
    assert model["deployment"] == NAME
    assert model["mgmt"] == {"cidr": "192.0.2.0/24"}


def test_server_rejects_unknown_and_traversal(server, state):
    (state / "config").mkdir()
    assert _status(server + "/api/deployments/nosuch") == 404
    assert _status(server + "/api/deployments/..%2Fconfig") == 404
    assert _status(server + "/api/deployments/.hidden") == 404
    assert _status(server + "/elsewhere") == 404


def test_server_unreadable_deployment_is_404(server, state):
    (state / "deployments" / "broken").mkdir()
    assert _status(server + "/api/deployments/broken") == 404


def test_server_reads_state_on_every_request(server, state):
    shutil.copytree(state / "deployments" / NAME, state / "deployments" / "late")
    _, _, body = _get(server + "/api/deployments")
    assert [d["name"] for d in json.loads(body)] == [NAME, "late"]


def test_web_unknown_name_fails_before_serving(state, monkeypatch, capsys):
    monkeypatch.setenv("OLAB_STATE_DIR", str(state))
    assert cli.main(["web", "nosuch", "--port", "0"]) == 2
    assert "no deployment nosuch" in capsys.readouterr().err


def _start(state, *args):
    env = {**os.environ, "OLAB_STATE_DIR": str(state), "OLAB_CONFIG": str(EXAMPLE)}
    p = subprocess.Popen(
        [sys.executable, "-m", "olab", "web", "--port", "0", *args],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    return p, p.stdout.readline().strip()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_web_prints_url_and_stops_on_signal(state, sig):
    p, line = _start(state, NAME)
    try:
        m = re.fullmatch(rf"olab web: (http://127\.0\.0\.1:(\d+)/)#{NAME}", line)
        assert m, line
        assert _get(m.group(1) + "api/deployments")[0] == 200
        p.send_signal(sig)
        assert p.wait(timeout=10) == 0
    finally:
        p.kill()


def test_web_url_without_name_has_no_anchor(state):
    p, line = _start(state)
    try:
        assert re.fullmatch(r"olab web: http://127\.0\.0\.1:\d+/", line), line
    finally:
        p.kill()
        p.wait()


def test_page_loads_nothing_from_outside(server):
    page = _get(server + "/")[2].decode()
    # The SVG namespace URI is an identifier, not a request.
    assert not re.search(r"""(src|href|action)\s*=\s*["']?(https?:)?//""", page, re.I)
    assert not re.search(r"""(url\(|@import)\s*["']?(https?:)?//""", page, re.I)
    assert not re.search(r"""fetch\(\s*["'`](https?:)?//""", page, re.I)


def _gateway_lab(dep):
    def alloc(d):
        d["networks"] = {
            "mgmt": {"cidr": "198.51.100.0/24", "vlan": 3100},
            **d["networks"],
        }
        for n in d["nodes"]:
            n["mgmt"] = "198.51.100.10" if n["key"] == "core" else "198.51.100.1"

    def endpoints(d):
        d["jump_host"] = "olab@203.0.113.9"
        d["components"]["core"]["hosts"][0]["outside"] = "203.0.113.9"

    _edit(dep / "allocation.json", alloc)
    _edit(dep / "endpoints.json", endpoints)


def test_gateway_lab_draws_isolated_mgmt_rail(dep):
    _gateway_lab(dep)
    model = build_model(dep, _proxmox())
    assert model["mgmt"] == {"cidr": "198.51.100.0/24"}
    assert "mgmt" not in [n["name"] for n in model["networks"]]
    assert [n["name"] for n in model["networks"]] == ["db", "msgbus", "sim"]


def test_gateway_card_has_outside_and_direct_ssh(dep):
    _gateway_lab(dep)
    model = build_model(dep, _proxmox())
    gw = _vm(model, "core")
    assert gw["outside"] == "203.0.113.9"
    assert gw["ssh"] == "ssh olab@203.0.113.9"
    nl6 = _vm(model, "nl6")
    assert nl6["outside"] is None
    assert nl6["ssh"] == "ssh -J olab@203.0.113.9 olab@198.51.100.1"


def test_routed_lab_has_no_outside(dep):
    assert all(v["outside"] is None for v in build_model(dep, _proxmox())["vms"])


def test_gateway_lab_draws_outside_rail_from_provider_config(dep):
    _gateway_lab(dep)
    cfg = dataclasses.replace(_proxmox(), outside=OutsideNet(bridge="vmbr2", vlan=20))
    assert build_model(dep, cfg)["outside"] == {"name": "vmbr2", "vlan": 20}


def test_outside_rail_names_network_or_portgroup(dep):
    _gateway_lab(dep)
    for out, name in [
        (OutsideNet(network="lab-out"), "lab-out"),
        (OutsideNet(portgroup="PG-OUT"), "PG-OUT"),
    ]:
        cfg = dataclasses.replace(_proxmox(), outside=out)
        assert build_model(dep, cfg)["outside"] == {"name": name, "vlan": None}


def test_outside_rail_without_provider_config(dep):
    _gateway_lab(dep)
    assert build_model(dep, None)["outside"] == {"name": None, "vlan": None}


def test_routed_lab_has_no_outside_rail(dep):
    cfg = dataclasses.replace(_proxmox(), outside=OutsideNet(bridge="vmbr2", vlan=20))
    assert build_model(dep, cfg)["outside"] is None


GRAFANA_PW = "grafana-secret-value"
PGADMIN_PW = "pgadmin-secret-value"


def _published(dep, comp, address, paths):
    """Give `comp` the URLs a gateway or monitoring VM publishes, and the monitor logins."""

    def endpoints(d):
        d["components"][comp]["urls"] = {p: f"https://{address}/{p}/" for p in paths}
        d["components"][comp]["logins"] = {"grafana": "admin", "pgadmin": "admin@olab.lab"}

    _edit(dep / "endpoints.json", endpoints)
    (dep / "secrets.json").write_text(
        json.dumps({"grafana_admin_password": GRAFANA_PW, "pgadmin_admin_password": PGADMIN_PW})
    )


def test_apps_follow_the_published_urls_opennms_first(dep):
    _gateway_lab(dep)
    _edit(dep / "endpoints.json", lambda d: d["components"]["core"].update(kind="gateway"))
    paths = ["grafana", "prometheus", "pyroscope", "opennms", "nl6", "kafka", "pgadmin"]
    _published(dep, "core", "203.0.113.9", paths)
    model = build_model(dep, _proxmox())
    assert model["apps_via"] == {"kind": "gateway", "address": "203.0.113.9"}
    assert [a["id"] for a in model["apps"]] == [
        "opennms",
        "grafana",
        "prometheus",
        "pyroscope",
        "nl6",
        "kafka",
        "pgadmin",
    ]
    assert model["apps"][0] == {
        "id": "opennms",
        "name": "OpenNMS",
        "url": "https://203.0.113.9/opennms/",
        "user": "admin",
        "password": True,
    }


def test_app_logins_and_no_login(dep):
    _published(dep, "core", "192.0.2.100", ["grafana", "prometheus", "kafka", "pgadmin"])
    apps = {a["id"]: a for a in build_model(dep, _proxmox())["apps"]}
    assert (apps["grafana"]["user"], apps["grafana"]["password"]) == ("admin", True)
    assert (apps["pgadmin"]["user"], apps["pgadmin"]["password"]) == ("admin@olab.lab", True)
    assert (apps["prometheus"]["user"], apps["prometheus"]["password"]) == (None, False)
    assert apps["kafka"]["name"] == "Kafka UI"


def test_monitor_entry_names_the_monitoring_vm(dep):
    def monitor(d):
        d["components"]["kafka"]["kind"] = "monitoring"

    _edit(dep / "endpoints.json", monitor)
    _published(dep, "kafka", "192.0.2.102", ["grafana"])
    assert build_model(dep, _proxmox())["apps_via"] == {"kind": "monitor", "address": "192.0.2.102"}


def test_lab_without_proxy_lists_opennms_on_mgmt(dep):
    # endpoints.json records the URL on the Core (#197); olab web does not build its own.
    _edit(
        dep / "endpoints.json",
        lambda d: d["components"]["core"].update(
            urls={"opennms": "https://192.0.2.100:8443/opennms/"}
        ),
    )
    model = build_model(dep, _proxmox())
    assert model["apps_via"] == {"kind": "mgmt", "address": None}
    assert model["apps"] == [
        {
            "id": "opennms",
            "name": "OpenNMS",
            "url": "https://192.0.2.100:8443/opennms/",
            "user": "admin",
            "password": True,
        }
    ]


def test_lab_without_recorded_urls_has_no_apps(dep):
    model = build_model(dep, _proxmox())
    assert model["apps_via"] == {"kind": "mgmt", "address": None}
    assert model["apps"] == []


def test_lab_without_proxy_or_core_has_no_apps(dep):
    _edit(dep / "endpoints.json", lambda d: d["components"].pop("core"))
    model = build_model(dep, _proxmox())
    assert model["apps"] == []


def test_model_never_carries_passwords(dep):
    _published(dep, "core", "192.0.2.100", ["grafana", "pgadmin", "opennms"])
    text = json.dumps(build_model(dep, _proxmox()))
    assert GRAFANA_PW not in text
    assert PGADMIN_PW not in text


def test_server_password_on_request(server, dep):
    _published(dep, "core", "192.0.2.100", ["grafana", "pgadmin", "opennms", "prometheus"])
    base = f"{server}/api/deployments/{NAME}/password"
    status, headers, body = _get(base + "/grafana")
    assert status == 200
    assert headers["Cache-Control"] == "no-store"
    assert json.loads(body) == {"password": GRAFANA_PW}
    assert json.loads(_get(base + "/pgadmin")[2]) == {"password": PGADMIN_PW}
    assert json.loads(_get(base + "/opennms")[2]) == {"password": "admin"}
    assert _status(base + "/prometheus") == 404
    assert _status(base + "/nosuch") == 404
    assert _status(f"{server}/api/deployments/nosuch/password/grafana") == 404


def test_server_password_without_secrets_file_is_404(server, dep):
    _published(dep, "core", "192.0.2.100", ["grafana"])
    (dep / "secrets.json").unlink()
    assert _status(f"{server}/api/deployments/{NAME}/password/grafana") == 404


def test_page_opens_apps_in_a_new_tab(server):
    page = _get(server + "/")[2].decode()
    assert 'target = "_blank"' in page
    assert 'rel = "noopener noreferrer"' in page


def _status_as(url, host):
    req = urllib.request.Request(url, headers={"Host": host})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


@pytest.mark.parametrize("path", ["/", "/api/deployments", f"/api/deployments/{NAME}"])
def test_server_refuses_a_foreign_host_name(server, path):
    port = server.rsplit(":", 1)[1]
    assert _status_as(server + path, f"attacker.example:{port}") == 403


def test_server_refuses_password_for_a_foreign_host_name(server, dep):
    _published(dep, "core", "192.0.2.100", ["grafana"])
    url = f"{server}/api/deployments/{NAME}/password/grafana"
    assert _status_as(url, "attacker.example") == 403


@pytest.mark.parametrize(
    "host", ["127.0.0.1:8480", "localhost:8480", "LOCALHOST", "[::1]:8480", "192.0.2.7"]
)
def test_server_accepts_ip_literals_and_localhost(server, host):
    assert _status_as(server + "/api/deployments", host) == 200


def test_server_accepts_its_own_host_name(server, monkeypatch):
    monkeypatch.setattr("olab.web.socket.gethostname", lambda: "Lab-Box")
    assert _status_as(server + "/api/deployments", "lab-box:8480") == 200


def test_server_refuses_a_request_without_host(server):
    host, port = server.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port))) as c:
        c.sendall(b"GET /api/deployments HTTP/1.0\r\n\r\n")
        assert c.recv(64).split(b"\r\n")[0].endswith(b"403 Forbidden")
