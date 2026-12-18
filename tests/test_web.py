# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import dataclasses
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from olab import cli, editor, setup
from olab.allocate import AllocationError
from olab.checks import steps_for
from olab.config import OutsideNet, load_config
from olab.setup import SSH_DIR_MESSAGE
from olab.state import state_root
from olab.web import UnreadableError, WebServer, build_model, list_deployments
from tests.helpers import (
    COMPOSE_FIXTURE,
    EXAMPLE,
    EXAMPLE_API,
    ROOT,
    TOKEN,
    FakeRunner,
    compose_lab,
    engine_runner,
    kvm_host,
)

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


def test_ssh_line_carries_the_config_key(dep):
    """Without -i ssh offers the default identities, which the VMs do not know (#224)."""
    model = build_model(dep, _proxmox(), "~/.ssh/olab_ed25519")
    core = _vm(model, "core")
    assert core["ssh"] == "ssh -i ~/.ssh/olab_ed25519 -J root@pve.example.net olab@192.0.2.100"
    # External hosts are the user's own machines; their key is not olab's to know.
    assert model["external"][0]["ssh"] == "ssh -J root@pve.example.net ubuntu@192.0.2.50"


def test_gateway_ssh_line_carries_the_config_key(dep):
    def outside(d):
        d["components"]["core"]["hosts"][0]["outside"] = "203.0.113.77"

    _edit(dep / "endpoints.json", outside)
    core = _vm(build_model(dep, _proxmox(), "~/.ssh/olab_ed25519"), "core")
    assert core["ssh"] == "ssh -i ~/.ssh/olab_ed25519 olab@203.0.113.77"


def test_server_model_ssh_line_uses_the_config_key(server):
    _, _, body = _get(f"{server}/api/deployments/{NAME}")
    core = _vm(json.loads(body), "core")
    assert core["ssh"].startswith("ssh -i ") and "/.ssh/id_ed25519 -J " in core["ssh"]


def _vm(model, key):
    return next(v for v in model["vms"] if v["key"] == key)


def _edit(path: Path, mutate) -> None:
    data = json.loads(path.read_text())
    mutate(data)
    path.write_text(json.dumps(data))


def test_resources_come_from_tfvars_with_the_kind_default_disk(dep):
    core = _vm(build_model(dep, _proxmox()), "core")
    # c4-m16 without -d, opennms-core default disk 40 GB.
    assert (core["vcpu"], core["memory_gib"], core["disk_gb"]) == (4, 16, 40)
    assert (core["kind"], core["version"]) == ("opennms-core", "36.0.6")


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


@pytest.mark.parametrize("path", ["/", "/editor"])
def test_page_loads_nothing_from_outside(server, path):
    page = _get(server + path)[2].decode()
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
    def record(d):
        d["components"]["core"].update(urls={"opennms": "https://192.0.2.100:8443/opennms/"})
        d["components"]["nl6"].update(urls={"nl6": "http://192.0.2.104:8080/"})

    _edit(dep / "endpoints.json", record)
    model = build_model(dep, _proxmox())
    assert model["apps_via"] == {"kind": "mgmt", "address": None}
    # Every component that records a URL is listed, not only the first one (#226).
    assert model["apps"] == [
        {
            "id": "opennms",
            "name": "OpenNMS",
            "url": "https://192.0.2.100:8443/opennms/",
            "user": "admin",
            "password": True,
        },
        {
            "id": "nl6",
            "name": "nl6",
            "url": "http://192.0.2.104:8080/",
            "user": None,
            "password": False,
        },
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


def _setup_config(tmp_path, monkeypatch) -> Path:
    """A copy of the example config, with its keys under tmp_path/.ssh."""
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    pub = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey olab@example.net\n"
    (ssh / "id_ed25519.pub").write_text(pub)
    (ssh / "id_ed25519").write_text("not a real key\n")
    config = tmp_path / "config.yml"
    shutil.copy(EXAMPLE, config)
    monkeypatch.setenv("OLAB_HOST_HOME", str(tmp_path))
    return config


def _serve(state, config, runner):
    srv = WebServer("127.0.0.1", 0, state, runner=runner, config=config)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def setup_server(state, tmp_path, monkeypatch, fake_api):
    """olab web on a copy of the example config, with its keys under tmp_path/.ssh."""
    config = _setup_config(tmp_path, monkeypatch)
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN", raising=False)
    runner = FakeRunner()
    srv = _serve(state, config, runner)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield SimpleNamespace(url=url, config=config, runner=runner)
    srv.shutdown()
    srv.server_close()


def _post(url, data, ctype="application/json", headers=None):
    """POST `data` (JSON-encoded unless bytes) and return (status, decoded JSON body)."""
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    req = urllib.request.Request(
        url, data=body, method="POST", headers={"Content-Type": ctype, **(headers or {})}
    )
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _example_raw():
    return yaml.safe_load(EXAMPLE.read_text())


ENDPOINT = "https://pve.example.net:8006/"
OTHER_ENDPOINT = "https://kvm.example.net:8006/"


def _token_body(endpoint=ENDPOINT):
    return {"token": TOKEN, "api_token_env": "PROXMOX_VE_API_TOKEN", "endpoint": endpoint}


def _paste_token(url, endpoint=ENDPOINT):
    """Hand olab web the token, as the page does in the API token step."""
    assert _post(url + "/api/setup/token", _token_body(endpoint)) == (200, {"ok": True})


def _raw_for(endpoint):
    raw = _example_raw()
    raw["providers"]["proxmox"]["endpoint"] = endpoint
    return raw


def test_setup_page_served(server):
    status, headers, body = _get(server + "/setup")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    assert b"<title>olab setup</title>" in body


def test_setup_page_lists_the_seven_steps(server):
    _, _, body = _get(server + "/setup")
    for label in ("Host", "API token", "SSH access", "Node", "Networks", "VM ids", "Summary"):
        assert label.encode() in body
    assert b"http://" not in body and b"https://" not in body.replace(b"https://<", b"")


def test_setup_page_has_kvm_blocks(server):
    _, _, body = _get(server + "/setup")
    assert b'data-provider="kvm"' in body
    assert b'data-provider="proxmox"' in body
    for label in ("Host", "SSH access", "Pool", "Networks", "Image", "Summary"):
        assert f">{label}<".encode() in body or f'"{label}"'.encode() in body
    for label in ("API token", "Node and storage", "VM ids"):
        assert label.encode() in body
    assert b"olab prepare --provider kvm" in body
    assert b'kvm: ["host", "ssh", "pool", "networks", "image", "save"]' in body


def test_setup_page_has_vmware_blocks(server):
    _, _, body = _get(server + "/setup")
    assert b'data-provider="vmware"' in body
    for label in ("Host", "Password", "SSH access", "Placement", "Networks", "Template", "Summary"):
        assert f">{label}<".encode() in body or f'"{label}"'.encode() in body
    # The Proxmox and KVM steps stay.
    for label in ("API token", "Node and storage", "VM ids", "Pool", "Image"):
        assert label.encode() in body
    assert b'data-provider="proxmox"' in body
    assert b'data-provider="kvm"' in body
    assert b"vmware: [" in body
    assert b"VSPHERE_PASSWORD" in body
    assert b"olab prepare --provider vmware" in body
    assert b"olab up -f catalog/core-single.yml --provider vmware" in body
    assert b"a machine of yours on the management network" in body


def test_setup_state_has_no_token(setup_server):
    state = json.loads(_get(setup_server.url + "/api/setup")[2])
    assert state["path"] == str(setup_server.config)
    assert state["exists"] is True
    assert state["error"] is None
    assert state["token_set"] is False
    assert state["token_endpoint"] is None
    assert state["steps"] == ["host", "token", "ssh", "node", "networks", "vm_ids", "save"]
    assert state["raw"]["providers"]["proxmox"]["node"] == "pve"
    assert _post(setup_server.url + "/api/setup/token", _token_body()) == (200, {"ok": True})
    _, _, text = _get(setup_server.url + "/api/setup")
    assert json.loads(text)["token_set"] is True
    assert json.loads(text)["token_endpoint"] == ENDPOINT
    assert TOKEN.encode() not in text


def test_setup_post_requires_json_content_type(server):
    status, body = _post(server + "/api/setup/check", b"step=host", ctype="text/plain")
    assert status == 415
    assert "error" in body


def test_setup_post_rejects_large_body(server):
    big = {"Content-Length": str(1024 * 1024 + 1)}
    status, body = _post(server + "/api/setup/check", b"{}", headers=big)
    assert status == 413
    assert "error" in body


@pytest.mark.parametrize("data", [b"[1, 2]", b"{not json", b""])
def test_setup_post_rejects_a_body_that_is_not_an_object(server, data):
    assert _post(server + "/api/setup/check", data)[0] == 400


def test_setup_post_refuses_a_foreign_host_name(server):
    port = server.rsplit(":", 1)[1]
    status, _ = _post(
        server + "/api/setup/token",
        {"token": TOKEN, "api_token_env": "PROXMOX_VE_API_TOKEN"},
        headers={"Host": f"attacker.example:{port}"},
    )
    assert status == 403


def test_setup_token_then_check_uses_it(setup_server, fake_api):
    url = setup_server.url + "/api/setup"
    raw = _example_raw()
    before = _post(url + "/check", {"step": "token", "raw": raw})[1]["results"]
    assert before[0]["status"] == "fail"
    assert "PROXMOX_VE_API_TOKEN" in before[0]["message"]
    assert (
        _post(url + "/token", {"token": "", "api_token_env": "X", "endpoint": ENDPOINT})[0] == 400
    )
    assert _post(url + "/token", {"token": TOKEN, "api_token_env": "X"})[0] == 400
    assert _post(url + "/token", _token_body()) == (200, {"ok": True})
    status, after = _post(url + "/check", {"step": "token", "raw": raw})
    assert status == 200
    assert {r["status"] for r in after["results"]} == {"pass"}
    assert fake_api.calls[-1] == ("https://pve.example.net:8006/", TOKEN, False)
    assert TOKEN not in json.dumps(after)


def test_setup_check_returns_results(setup_server, fake_api):
    url = setup_server.url + "/api/setup/check"
    status, body = _post(url, {"step": "host", "raw": _example_raw()})
    assert status == 200
    endpoint = {"key": "providers.proxmox.endpoint", "status": "pass"}
    assert body == {"results": [endpoint | {"message": "Proxmox API answers"}]}
    assert _post(url, {"step": "nosuch", "raw": _example_raw()})[0] == 400


def test_setup_choices_lists_nodes_and_storages(setup_server, fake_api):
    _paste_token(setup_server.url)
    status, body = _post(
        setup_server.url + "/api/setup/choices", {"step": "node", "raw": _example_raw()}
    )
    assert status == 200
    assert body["nodes"] == ["pve"]
    assert [s["name"] for s in body["storages"]] == ["local-lvm", "local"]


def _insecure(raw):
    raw["providers"]["proxmox"]["insecure"] = True
    return raw


def test_setup_save_dry_run_returns_diff(setup_server):
    before = setup_server.config.read_text()
    status, body = _post(
        setup_server.url + "/api/setup/save", {"raw": _insecure(_example_raw()), "dry_run": True}
    )
    assert status == 200
    assert body["changed"] is True
    assert body["error"] is None
    assert "+    insecure: true" in body["diff"]
    assert setup_server.config.read_text() == before


def test_setup_save_writes_and_backs_up(setup_server):
    before = setup_server.config.read_text()
    status, body = _post(
        setup_server.url + "/api/setup/save", {"raw": _insecure(_example_raw()), "dry_run": False}
    )
    assert status == 200
    assert body["written"] is True
    assert Path(body["backup"]).read_text() == before
    saved = yaml.safe_load(setup_server.config.read_text())
    assert saved["providers"]["proxmox"]["insecure"] is True


def test_setup_save_invalid_is_422_with_path(setup_server):
    before = setup_server.config.read_text()
    raw = _example_raw()
    raw["ssh_private_key"] = "/etc/olab/id_ed25519"
    status, body = _post(setup_server.url + "/api/setup/save", {"raw": raw, "dry_run": False})
    assert status == 422
    assert body == {"error": {"path": "ssh_private_key", "message": SSH_DIR_MESSAGE}}
    assert setup_server.config.read_text() == before


def test_setup_template_fills_id(setup_server, fake_api):
    _paste_token(setup_server.url)
    url = setup_server.url + "/api/setup/template"
    assert _post(url, {"raw": _example_raw()}) == (
        200,
        {"template_vm_id": 9100, "message": "template VM 9100"},
    )


@pytest.mark.parametrize(
    "resources, message",
    [
        ([], "no template VM on pve, run olab prepare"),
        (
            [
                {"type": "qemu", "vmid": 9100, "node": "pve", "template": 1},
                {"type": "qemu", "vmid": 9101, "node": "pve", "template": 1},
            ],
            "several templates on pve: 9100, 9101, set template_vm_id by hand",
        ),
    ],
)
def test_setup_template_none_or_several(setup_server, fake_api, resources, message):
    fake_api({**EXAMPLE_API, "cluster/resources": resources})
    _paste_token(setup_server.url)
    body = _post(setup_server.url + "/api/setup/template", {"raw": _example_raw()})[1]
    assert body == {"template_vm_id": None, "message": message}


def test_web_opens_the_deployments_without_config(lab, capsys, monkeypatch):
    lab["cfg_path"].unlink()
    monkeypatch.setattr(WebServer, "serve_forever", lambda self: None)
    monkeypatch.setattr("olab.cli.signal.signal", lambda *a: None)
    assert cli.main(["web", "--port", "0"]) == 0
    line = capsys.readouterr().out.strip()
    assert re.fullmatch(r"olab web: http://127\.0\.0\.1:\d+/", line), line


def test_setup_check_host_without_endpoint_fails(setup_server):
    raw = _example_raw()
    del raw["providers"]["proxmox"]["endpoint"]
    status, body = _post(setup_server.url + "/api/setup/check", {"step": "host", "raw": raw})
    assert status == 200
    assert body == {
        "results": [{"key": "providers.proxmox.endpoint", "status": "fail", "message": "missing"}]
    }


def test_setup_template_without_endpoint(setup_server):
    status, body = _post(setup_server.url + "/api/setup/template", {"raw": {}})
    assert status == 200
    assert body == {"template_vm_id": None, "message": "providers.proxmox.endpoint is missing"}


def test_setup_post_unexpected_error_is_500(setup_server, monkeypatch, capsys):
    def boom(raw, token, provider=None):
        raise RuntimeError(f"secret detail {TOKEN}")

    monkeypatch.setattr("olab.web.find_template", boom)
    status, body = _post(setup_server.url + "/api/setup/template", {"raw": _example_raw()})
    assert status == 500
    assert body == {"error": "internal error, see the olab web terminal"}
    err = capsys.readouterr().err
    assert "RuntimeError" in err
    assert "/api/setup/template" in err
    assert TOKEN not in err
    assert "secret detail" not in err


def test_setup_token_names_stay_out_of_ssh_env(state, tmp_path, monkeypatch, fake_api):
    config = _setup_config(tmp_path, monkeypatch)
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", TOKEN)
    monkeypatch.setenv("OTHER_TOKEN", TOKEN)
    runner = FakeRunner()
    srv = _serve(state, config, runner)
    url = f"http://127.0.0.1:{srv.server_address[1]}/api/setup"
    try:
        body = {"token": TOKEN, "api_token_env": "OTHER_TOKEN", "endpoint": ENDPOINT}
        assert _post(url + "/token", body) == (200, {"ok": True})
        assert _post(url + "/check", {"step": "ssh", "raw": _example_raw()})[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()
    envs = [env for argv, env, _ in runner.calls if argv[0] == "ssh"]
    assert envs
    for env in envs:
        assert "PROXMOX_VE_API_TOKEN" not in env
        assert "OTHER_TOKEN" not in env


def test_rehearse_endpoint_409_without_token(setup_server):
    status, body = _post(setup_server.url + "/api/setup/rehearse", {})
    assert (status, body) == (409, {"error": "paste the token first"})


def test_rehearse_endpoint_runs_plan(setup_server, monkeypatch):
    monkeypatch.setenv("OLAB_HOME", str(ROOT))
    _paste_token(setup_server.url)
    status, result = _post(setup_server.url + "/api/setup/rehearse", {})
    assert status == 200
    assert result["status"] == "pass"
    assert TOKEN not in json.dumps(result)
    assert "plan" in [c[0][2] for c in setup_server.runner.non_ssh()]


def test_rehearse_endpoint_returns_allocation_failure(setup_server, monkeypatch):
    def no_fit(spec, pcfg, state_root):
        raise AllocationError("no numa node fits probe")

    monkeypatch.setattr(setup, "allocate", no_fit)
    _paste_token(setup_server.url)
    status, result = _post(setup_server.url + "/api/setup/rehearse", {})
    assert (status, result) == (
        200,
        {"key": "providers.proxmox", "status": "fail", "message": "no numa node fits probe"},
    )


def _token_for(url, fake_api, endpoint):
    """The token the API client got for a node check posted with `endpoint`."""
    _post(url + "/api/setup/check", {"step": "node", "raw": _raw_for(endpoint)})
    [token] = {t for e, t, _ in fake_api.calls if e == endpoint}
    fake_api.calls.clear()
    return token


def test_token_is_used_only_for_the_endpoint_it_was_pasted_for(setup_server, fake_api):
    url = setup_server.url + "/api/setup"
    _paste_token(setup_server.url)
    other = _post(url + "/check", {"step": "token", "raw": _raw_for(OTHER_ENDPOINT)})[1]
    [r] = other["results"]
    assert (r["status"], r["key"]) == ("fail", "providers.proxmox.api_token_env")
    assert r["message"].startswith("paste the token")
    assert _token_for(setup_server.url, fake_api, OTHER_ENDPOINT) is None
    for what in ("choices", "template"):
        _post(f"{url}/{what}", {"step": "node", "raw": _raw_for(OTHER_ENDPOINT)})
        assert {t for _, t, _ in fake_api.calls} == {None}
        fake_api.calls.clear()
    # The same endpoint, with or without the trailing slash, gets the token.
    assert _token_for(setup_server.url, fake_api, ENDPOINT) == TOKEN
    assert _token_for(setup_server.url, fake_api, ENDPOINT.rstrip("/")) == TOKEN


def test_token_from_the_environment_is_bound_to_the_config_endpoint(
    state, tmp_path, monkeypatch, fake_api
):
    config = _setup_config(tmp_path, monkeypatch)
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", TOKEN)
    srv = _serve(state, config, FakeRunner())
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert srv.token_endpoint == ENDPOINT
        assert _token_for(url, fake_api, ENDPOINT) == TOKEN
        assert _token_for(url, fake_api, OTHER_ENDPOINT) is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_rehearse_refuses_a_token_pasted_for_another_endpoint(setup_server):
    _paste_token(setup_server.url, OTHER_ENDPOINT)
    status, body = _post(setup_server.url + "/api/setup/rehearse", {})
    assert (status, body) == (409, {"error": "paste the token first"})
    assert setup_server.runner.non_ssh() == []


def test_token_is_written_to_no_file(setup_server, state, monkeypatch):
    monkeypatch.setenv("OLAB_HOME", str(ROOT))
    url = setup_server.url + "/api/setup"
    _paste_token(setup_server.url)
    raw = _insecure(_example_raw())
    for step in ("host", "token", "ssh", "node", "networks", "vm_ids"):
        assert _post(url + "/check", {"step": step, "raw": raw})[0] == 200
    status, saved = _post(url + "/save", {"raw": raw, "dry_run": False})
    assert (status, saved["written"]) == (200, True)
    assert _post(url + "/rehearse", {})[1]["status"] == "pass"
    # The config dir holds the config, its backup, the keys and the state root.
    roots = {setup_server.config.parent, state, state_root()}
    files = [f for root in roots if root.is_dir() for f in root.rglob("*") if f.is_file()]
    assert Path(saved["backup"]) in files
    assert [f for f in files if TOKEN.encode() in f.read_bytes()] == []


def _kvm_raw():
    raw = _example_raw()
    raw["default_provider"] = "kvm"
    raw["providers"] = {"kvm": raw["providers"]["kvm"]}
    return raw


@pytest.fixture
def kvm_setup_server(state, tmp_path, monkeypatch, fake_api):
    """olab web on a KVM-only copy of the example config, with a scripted KVM host."""
    config = _setup_config(tmp_path, monkeypatch)
    config.write_text(yaml.safe_dump(_kvm_raw(), sort_keys=False))
    monkeypatch.setenv("OLAB_STATE_DIR", str(tmp_path / "olab-state"))
    monkeypatch.setenv("OLAB_HOME", str(ROOT))
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN", raising=False)
    runner = FakeRunner(stdout={"ssh": kvm_host()})
    srv = _serve(state, config, runner)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield SimpleNamespace(url=url, config=config, runner=runner)
    srv.shutdown()
    srv.server_close()


def test_setup_state_steps_follow_provider(kvm_setup_server):
    state = json.loads(_get(kvm_setup_server.url + "/api/setup")[2])
    assert state["provider"] == "kvm"
    assert state["steps"] == ["host", "ssh", "pool", "networks", "image", "save"]


def test_setup_state_steps_default_to_proxmox(setup_server):
    state = json.loads(_get(setup_server.url + "/api/setup")[2])
    assert state["provider"] == "proxmox"
    assert state["steps"] == ["host", "token", "ssh", "node", "networks", "vm_ids", "save"]


def test_setup_check_kvm_step_without_token(kvm_setup_server, fake_api):
    url = kvm_setup_server.url + "/api/setup"
    status, body = _post(url + "/check", {"step": "pool", "raw": _kvm_raw()})
    assert status == 200
    assert body["results"]
    assert {r["key"] for r in body["results"]} <= {
        "providers.kvm.storage_pool",
        "providers.kvm.jump_host",
        "ssh_private_key",
    }
    status, body = _post(url + "/choices", {"step": "pool", "raw": _kvm_raw()})
    assert status == 200
    assert "default" in json.dumps(body)
    # A Proxmox step is not a KVM step, and a KVM step is not a Proxmox one.
    status, body = _post(url + "/check", {"step": "token", "raw": _kvm_raw()})
    assert (status, body) == (400, {"error": "unknown step token"})
    status, body = _post(url + "/check", {"step": "pool", "raw": _example_raw()})
    assert (status, body) == (400, {"error": "unknown step pool"})
    status, body = _post(url + "/choices", {"step": "node", "raw": _kvm_raw()})
    assert (status, body) == (400, {"error": "unknown step node"})
    assert fake_api.calls == []
    for _, env, _ in kvm_setup_server.runner.calls:
        assert TOKEN not in json.dumps(env)


def test_setup_image_endpoint(kvm_setup_server):
    url = kvm_setup_server.url + "/api/setup/image"
    status, body = _post(url, {"raw": _kvm_raw()})
    assert status == 200
    assert body["present"] is True
    status, body = _post(url, {"raw": _example_raw()})
    assert (status, body) == (400, {"error": "image applies to KVM"})


def test_setup_template_on_kvm_is_400(kvm_setup_server, fake_api):
    status, body = _post(kvm_setup_server.url + "/api/setup/template", {"raw": _kvm_raw()})
    assert (status, body) == (400, {"error": "template applies to Proxmox and vSphere"})
    assert fake_api.calls == []


def test_setup_rehearse_kvm_without_token_runs_plan(kvm_setup_server):
    status, result = _post(kvm_setup_server.url + "/api/setup/rehearse", {})
    assert status == 200
    assert result == {
        "key": "providers.kvm",
        "status": "pass",
        "message": "tofu plan succeeded for one VM",
    }
    tofu = kvm_setup_server.runner.non_ssh()
    assert [c[0][2] for c in tofu] == ["init", "plan"]
    for _, env, _ in tofu:
        assert "TF_VAR_proxmox_api_token" not in env


def test_setup_rehearse_without_a_provider_is_409(setup_server):
    raw = _example_raw()
    del raw["default_provider"]
    setup_server.config.write_text(yaml.safe_dump(raw, sort_keys=False))
    status, body = _post(setup_server.url + "/api/setup/rehearse", {})
    assert (status, body) == (409, {"error": "save the config first"})


def test_setup_rehearse_kvm_keeps_the_process_token_out(state, tmp_path, monkeypatch, fake_api):
    config = _setup_config(tmp_path, monkeypatch)
    config.write_text(yaml.safe_dump(_kvm_raw(), sort_keys=False))
    monkeypatch.setenv("OLAB_STATE_DIR", str(tmp_path / "olab-state"))
    monkeypatch.setenv("OLAB_HOME", str(ROOT))
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", TOKEN)
    runner = FakeRunner(stdout={"ssh": kvm_host()})
    srv = _serve(state, config, runner)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        status, result = _post(url + "/api/setup/rehearse", {})
    finally:
        srv.shutdown()
        srv.server_close()
    assert (status, result["status"]) == (200, "pass")
    assert {c[0][0] for c in runner.calls} == {"ssh", "tofu"}
    for _, env, _ in runner.calls:
        assert "PROXMOX_VE_API_TOKEN" not in env
        assert TOKEN not in env.values()


def test_setup_body_provider_routes_a_proxmox_default_raw_to_kvm(kvm_setup_server, fake_api):
    url = kvm_setup_server.url + "/api/setup"
    raw = _example_raw()
    assert raw["default_provider"] == "proxmox"
    body = {"step": "pool", "raw": raw, "provider": "kvm"}
    status, answer = _post(url + "/check", body)
    assert status == 200
    assert {r["key"] for r in answer["results"]} == {"providers.kvm.storage_pool"}
    status, answer = _post(url + "/choices", body)
    assert (status, answer) == (200, {"pools": ["default"]})
    status, answer = _post(url + "/image", {"raw": raw, "provider": "kvm"})
    assert (status, answer["present"]) == (200, True)
    assert fake_api.calls == []


@pytest.mark.parametrize("provider", ["hyperv", "", 3])
def test_setup_unknown_body_provider_is_400(kvm_setup_server, provider):
    body = {"step": "pool", "raw": _kvm_raw(), "provider": provider}
    status, answer = _post(kvm_setup_server.url + "/api/setup/check", body)
    assert (status, answer) == (400, {"error": f"unknown provider {provider}"})


def test_setup_dry_run_as_proxmox_keeps_the_kvm_default(kvm_setup_server):
    raw = _kvm_raw()
    raw["providers"]["proxmox"] = _example_raw()["providers"]["proxmox"]
    body = {"raw": raw, "dry_run": True, "provider": "proxmox"}
    status, answer = _post(kvm_setup_server.url + "/api/setup/save", body)
    assert status == 200
    changed = [x for x in answer["diff"].splitlines() if x[:1] in "+-" and x[:3] not in "+++---"]
    assert changed and not [x for x in changed if "default_provider" in x]
    assert answer["error"] is None


def test_setup_rehearse_follows_the_body_provider(kvm_setup_server):
    url = kvm_setup_server.url + "/api/setup/rehearse"
    status, answer = _post(url, {"provider": "proxmox"})
    assert (status, answer) == (409, {"error": "save the config first"})
    status, answer = _post(url, {"provider": "kvm"})
    assert (status, answer["status"]) == (200, "pass")


def test_setup_page_names_the_provider_and_keeps_the_default(server):
    _, _, body = _get(server + "/setup")
    assert b"provider: state.provider" in body
    # default_provider is written only when the file has none.
    assert body.count(b"state.raw.default_provider = ") == 1
    assert b"if (!state.raw.default_provider) {" in body


def test_setup_page_picks_the_provider_in_the_header(server):
    """The header lists every provider the wizard sets up, and none sits in a step."""
    body = _get(server + "/setup")[2].decode()
    assert '<select id="provider-pick">' in body
    assert 'id="hypervisor"' not in body
    for provider in ("proxmox", "kvm", "vmware", "compose"):
        assert f"  {provider}: [" in body
    assert "olab check --provider compose" in body


def test_setup_page_has_the_steps_of_each_provider(server):
    """The page's own list of steps is the server's, for every provider it offers."""
    body = _get(server + "/setup")[2].decode()
    table = re.search(r"const STEPS_BY_PROVIDER = \{(.*?)\};", body, re.S)[1]
    page = {name: json.loads(steps) for name, steps in re.findall(r"(\w+): (\[.*?\])", table)}
    assert page == {name: list(steps_for(name)) for name in page}
    assert set(page) == {"proxmox", "kvm", "vmware", "compose"}


SERVER = "vcenter.example.net"
OTHER_SERVER = "esx1.example.net"


def _vmware_raw(server=SERVER):
    raw = _example_raw()
    raw["default_provider"] = "vmware"
    raw["providers"] = {"vmware": raw["providers"]["vmware"]}
    raw["providers"]["vmware"]["server"] = server
    return raw


def _secret_body(server=SERVER, provider="vmware"):
    return {
        "secret": TOKEN,
        "secret_env": "VSPHERE_PASSWORD",
        "provider": provider,
        "server": server,
    }


def _paste_password(url, server=SERVER):
    """Hand olab web the vCenter password, as the page does in the secret step."""
    assert _post(url + "/api/setup/token", _secret_body(server)) == (200, {"ok": True})


@pytest.fixture
def vmware_setup_server(state, tmp_path, monkeypatch, fake_vsphere):
    """olab web on a vSphere-only copy of the example config, with the fake vCenter."""
    config = _setup_config(tmp_path, monkeypatch)
    config.write_text(yaml.safe_dump(_vmware_raw(), sort_keys=False))
    monkeypatch.setenv("OLAB_STATE_DIR", str(tmp_path / "olab-state"))
    monkeypatch.setenv("OLAB_HOME", str(ROOT))
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN", raising=False)
    monkeypatch.delenv("VSPHERE_PASSWORD", raising=False)
    runner = FakeRunner()
    srv = _serve(state, config, runner)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    yield SimpleNamespace(url=url, config=config, runner=runner, srv=srv, vsphere=fake_vsphere)
    srv.shutdown()
    srv.server_close()


def _secret_check(url, raw):
    [r] = _post(url + "/api/setup/check", {"step": "secret", "raw": raw})[1]["results"]
    return r


def test_secret_is_bound_to_the_server(vmware_setup_server):
    s = vmware_setup_server
    _paste_password(s.url)
    assert (s.srv.secret_provider, s.srv.secret_server) == ("vmware", SERVER)
    assert _secret_check(s.url, _vmware_raw())["status"] == "pass"
    assert _secret_check(s.url, _vmware_raw(SERVER + "/"))["status"] == "pass"
    assert [server for server, _, _ in s.vsphere.calls] == [SERVER, SERVER + "/"]
    other = _secret_check(s.url, _vmware_raw(OTHER_SERVER))
    assert (other["status"], other["key"]) == ("fail", "providers.vmware.password_env")
    assert other["message"].startswith("paste the password")
    # A secret pasted for Proxmox never goes to a vCenter of the same name.
    assert _post(s.url + "/api/setup/token", _secret_body(provider="proxmox"))[0] == 200
    assert _secret_check(s.url, _vmware_raw())["status"] == "fail"
    state = json.loads(text := _get(s.url + "/api/setup")[2])
    assert (state["secret_set"], state["secret_provider"]) == (True, "proxmox")
    assert TOKEN.encode() not in text


def test_secret_endpoint_accepts_proxmox_aliases(setup_server):
    url = setup_server.url + "/api/setup"
    _paste_token(setup_server.url)
    state = json.loads(_get(url)[2])
    assert (state["secret_provider"], state["secret_server"]) == ("proxmox", ENDPOINT)
    assert (state["token_set"], state["token_endpoint"]) == (True, ENDPOINT)
    body = {"secret": TOKEN, "secret_env": "OTHER_TOKEN", "server": OTHER_ENDPOINT}
    assert _post(url + "/token", body) == (200, {"ok": True})
    state = json.loads(_get(url)[2])
    assert (state["secret_provider"], state["secret_server"]) == ("proxmox", OTHER_ENDPOINT)
    assert _post(url + "/token", {**body, "server": ""})[0] == 400
    assert _post(url + "/token", {**body, "provider": "kvm"})[0] == 400
    assert _post(url + "/token", {**body, "provider": ["vmware"]})[0] == 400


def test_setup_state_vmware_steps(vmware_setup_server):
    state = json.loads(_get(vmware_setup_server.url + "/api/setup")[2])
    assert state["provider"] == "vmware"
    steps = ["host", "secret", "ssh", "placement", "networks", "template", "save"]
    assert state["steps"] == steps
    assert (state["secret_set"], state["secret_server"], state["secret_provider"]) == (
        False,
        None,
        None,
    )
    assert state["image_name"] == "olab-ubuntu-26.04-20260927"


def test_setup_check_vmware_passes_the_secret(vmware_setup_server):
    s = vmware_setup_server
    url = s.url + "/api/setup"
    before = _secret_check(s.url, _vmware_raw())
    assert before["status"] == "fail" and "VSPHERE_PASSWORD" in before["message"]
    assert s.vsphere.calls == []
    _paste_password(s.url)
    status, after = _post(url + "/check", {"step": "placement", "raw": _vmware_raw()})
    assert status == 200 and {r["status"] for r in after["results"]} == {"pass"}
    status, found = _post(url + "/choices", {"step": "placement", "raw": _vmware_raw()})
    assert status == 200 and "dc1" in json.dumps(found)
    assert TOKEN not in json.dumps([after, found])
    assert _post(url + "/check", {"step": "ssh", "raw": _vmware_raw()})[0] == 200
    envs = [env for argv, env, _ in s.runner.calls if argv[0] == "ssh"]
    assert envs and all(TOKEN not in env.values() for env in envs)


def test_setup_template_vmware(vmware_setup_server):
    url = vmware_setup_server.url + "/api/setup/template"
    status, body = _post(url, {"raw": _vmware_raw()})
    assert status == 200 and body["template"] is None
    _paste_password(vmware_setup_server.url)
    status, body = _post(url, {"raw": _vmware_raw()})
    assert (status, body["template"]) == (200, "olab-ubuntu-26.04-20260927")


def test_setup_rehearse_vmware_sets_tf_var_only(vmware_setup_server):
    s = vmware_setup_server
    url = s.url + "/api/setup/rehearse"
    assert _post(url, {}) == (409, {"error": "paste the password first"})
    _paste_password(s.url, OTHER_SERVER)
    assert _post(url, {}) == (409, {"error": "paste the password first"})
    assert s.runner.calls == []
    _paste_password(s.url)
    status, result = _post(url, {})
    assert (status, result) == (
        200,
        {"key": "providers.vmware", "status": "pass", "message": "tofu plan succeeded for one VM"},
    )
    tofu = s.runner.non_ssh()
    assert [c[0][2] for c in tofu] == ["init", "plan"]
    for _, env, _ in tofu:
        assert env["TF_VAR_vsphere_password"] == TOKEN
        assert [k for k, v in env.items() if v == TOKEN] == ["TF_VAR_vsphere_password"]
        assert "VSPHERE_PASSWORD" not in env and "TF_VAR_proxmox_api_token" not in env


def test_kvm_default_picks_up_the_proxmox_token_from_env(state, tmp_path, monkeypatch):
    config = _setup_config(tmp_path, monkeypatch)
    raw = _example_raw()
    raw["default_provider"] = "kvm"
    config.write_text(yaml.safe_dump(raw, sort_keys=False))
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", TOKEN)
    monkeypatch.delenv("VSPHERE_PASSWORD", raising=False)
    srv = _serve(state, config, FakeRunner())
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert (srv.secret_provider, srv.secret_server) == ("proxmox", ENDPOINT)
        setup = json.loads(text := _get(url + "/api/setup")[2])
        assert (setup["secret_set"], setup["secret_provider"]) == (True, "proxmox")
        assert TOKEN.encode() not in text
    finally:
        srv.shutdown()
        srv.server_close()


def test_vmware_default_secret_from_env_is_bound_to_server(
    state, tmp_path, monkeypatch, fake_vsphere
):
    config = _setup_config(tmp_path, monkeypatch)
    config.write_text(yaml.safe_dump(_vmware_raw(), sort_keys=False))
    monkeypatch.setenv("VSPHERE_PASSWORD", TOKEN)
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", TOKEN)
    runner = FakeRunner()
    srv = _serve(state, config, runner)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert (srv.secret_provider, srv.secret_server) == ("vmware", SERVER)
        assert _secret_check(url, _vmware_raw())["status"] == "pass"
        assert _secret_check(url, _vmware_raw(OTHER_SERVER))["status"] == "fail"
        assert _post(url + "/api/setup/check", {"step": "ssh", "raw": _vmware_raw()})[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()
    envs = [env for argv, env, _ in runner.calls if argv[0] == "ssh"]
    assert envs
    for env in envs:
        assert "VSPHERE_PASSWORD" not in env and "PROXMOX_VE_API_TOKEN" not in env


def test_model_of_a_compose_lab(lab):
    """The compose provider has no mgmt network, and its containers no mgmt address or ssh."""
    compose_lab(lab)
    args = ["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"]
    assert cli.main(args, runner=engine_runner()) == 0
    d = lab["state"] / "deployments" / "compose-core-single"
    model = build_model(d, load_config(lab["cfg_path"]).provider("compose"))
    assert model["mgmt"] == {"cidr": None}
    assert all(vm["mgmt"] is None and vm["ssh"] is None for vm in model["vms"])
    # A compose lab writes no tfvars, so a healthy one reports nothing missing.
    assert model["missing"] == []
    sizes = {vm["key"]: (vm["vcpu"], vm["memory_gib"]) for vm in model["vms"]}
    assert sizes == {"database": (1, 1), "core": (2, 6), "nl6": (1, 1)}
    assert {a["url"] for a in model["apps"]} == {
        "http://127.0.0.1:18000/opennms/",
        "http://127.0.0.1:18001/",
    }


def test_model_of_a_compose_lab_without_its_project(lab):
    """A compose lab whose Compose project is gone names that file, not the VM tfvars."""
    compose_lab(lab)
    args = ["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"]
    assert cli.main(args, runner=engine_runner()) == 0
    d = lab["state"] / "deployments" / "compose-core-single"
    (d / "compose" / "compose.yml").unlink()
    model = build_model(d, load_config(lab["cfg_path"]).provider("compose"))
    assert model["missing"] == ["compose/compose.yml"]
    assert all(vm["vcpu"] is None for vm in model["vms"])


STACK = {"provider": "compose", "name": "opennms", "store": "victoriametrics"}


def test_editor_form(server):
    status, _, body = _get(server + "/api/editor")
    assert status == 200
    assert json.loads(body) == editor.form()


def test_editor_preview(server):
    assert _post(server + "/api/editor/preview", STACK) == (
        200,
        {"compose": editor.preview(STACK), "spec": editor.spec_file(STACK)},
    )


def test_editor_archive(server):
    req = urllib.request.Request(
        server + "/api/editor/archive",
        data=json.dumps(STACK).encode(),
        headers={"Content-Type": "application/json"},
    )
    status, headers, body = _get(req)
    assert status == 200
    assert headers["Content-Type"] == "application/gzip"
    assert headers["Content-Disposition"] == 'attachment; filename="opennms.tar.gz"'
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as tar:
        assert "opennms/compose.yml" in tar.getnames()


def test_editor_spec(server):
    req = urllib.request.Request(
        server + "/api/editor/spec",
        data=json.dumps(STACK).encode(),
        headers={"Content-Type": "application/json"},
    )
    status, headers, body = _get(req)
    assert status == 200
    assert headers["Content-Type"] == "application/yaml"
    assert headers["Content-Disposition"] == 'attachment; filename="opennms.yml"'
    assert body.decode() == editor.spec_file(STACK)


@pytest.mark.parametrize("what", ["preview", "archive", "spec"])
def test_editor_refusal_names_the_choice(server, what):
    status, body = _post(f"{server}/api/editor/{what}", {**STACK, "sizes": {"core": {"memory": 1}}})
    assert status == 422
    assert body["error"]["path"] == "sizes.core.memory"
    assert "4 to 512" in body["error"]["message"]


def test_editor_post_rules(server):
    url = server + "/api/editor/preview"
    assert _post(url, b"{}", ctype="text/plain")[0] == 415
    assert _post(url, b"[1]")[0] == 400
    assert _post(url, STACK, headers={"Host": "attacker.example"})[0] == 403
    assert _post(server + "/api/editor/nope", STACK)[0] == 404
    assert _post(server + "/api/editor", STACK)[0] == 404
    assert _status_as(server + "/editor", "attacker.example") == 403


def test_editor_works_without_config_or_state(tmp_path, monkeypatch):
    monkeypatch.setenv("OLAB_CONFIG", str(tmp_path / "none.yml"))
    runner = FakeRunner()
    root = tmp_path / "state"
    srv = _serve(root, tmp_path / "none.yml", runner)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert _get(url + "/editor")[0] == 200
        assert _get(url + "/api/editor")[0] == 200
        assert _post(url + "/api/editor/preview", STACK)[0] == 200
        req = urllib.request.Request(
            url + "/api/editor/archive",
            data=json.dumps(STACK).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert _get(req)[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()
    assert runner.calls == []
    assert not root.exists()


NAV = {"/": "Deployments", "/editor": "Editor", "/setup": "Provider Configuration"}


@pytest.mark.parametrize("path", NAV)
def test_every_page_has_the_header_and_navbar(server, path):
    page = _get(server + path)[2].decode()
    links = re.findall(
        r'<a href="([^"]+)"( aria-current="page")?>.*?<span>(.*?)</span>', page, re.S
    )
    assert {href: label for href, _, label in links} == NAV
    assert [href for href, current, _ in links if current] == [path]
    assert page.count("<header") == page.count("<h1") == 1
    assert "<span>OpenLab</span>" in page
    assert page.startswith("<!doctype html>")


def test_header_shows_the_logo_of_the_website(server):
    logo = (ROOT / "website" / "static" / "img" / "logo.svg").read_text()
    page = _get(server + "/")[2].decode()
    drawing = re.findall(r' d="([^"]+)"', logo)
    assert len(drawing) == 3
    assert all(f'd="{path}"' in page for path in drawing)


def test_deployments_page_shows_the_empty_flask(server):
    """Without a deployment, the page draws the glass of the logo's flask."""
    logo = (ROOT / "website" / "static" / "img" / "logo.svg").read_text()
    glass = re.search(r'fill="#dbe1ea"[^>]*d="([^"]+)"', logo)[1]
    page = _get(server + "/")[2].decode()
    assert page.count(f'd="{glass}"') == 2  # in the header logo and on the empty page
    assert 'href="/setup">Open Provider Configuration</a>' in page


def test_editor_page_title(server):
    assert "<title>olab stack editor</title>" in _get(server + "/editor")[2].decode()


def test_editor_page_holds_no_stack_facts(server):
    """Versions, ports and components come from the server, so they exist once."""
    page = _get(server + "/editor")[2].decode()
    for part in editor.form()["components"]:
        assert not part["version"] or part["version"] not in page
        assert part["about"] not in page
        assert not [p for p in part["ports"] if str(p["port"]) in page]


def test_editor_page_unpacks_with_the_file_modes(server):
    """Without p a strict umask shuts the containers out of their config."""
    assert "tar xpzf" in _get(server + "/editor")[2].decode()
