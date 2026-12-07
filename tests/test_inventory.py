# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
import shlex
from dataclasses import replace
from ipaddress import IPv4Address
from pathlib import Path

import yaml

from olab.allocate import allocate
from olab.config import load_config
from olab.endpoints import PGADMIN_EMAIL, build_endpoints, write_endpoints
from olab.gateway import gateway_traefik
from olab.inventory import build_inventory, lab_jump_host
from olab.spec import External, load_spec
from tests.helpers import gateway_spec_file

FIXTURE = Path(__file__).parent / "fixtures" / "core-single.yml"
EXAMPLE = Path(__file__).parent / "fixtures" / "config.example.yml"
KH = Path("/state dir/known_hosts")


def _setup(tmp_path, external=None):
    spec = load_spec(FIXTURE)
    if external:
        spec.external.update(external)
    cfg = load_config(EXAMPLE).provider("proxmox")
    return spec, allocate(spec, cfg, tmp_path), cfg


def test_inventory_groups(tmp_path):
    spec, alloc, cfg = _setup(tmp_path)
    inv = build_inventory(spec, alloc, cfg, Path("/k"), KH)["all"]
    g = inv["children"]
    assert list(g["database"]["hosts"]) == ["core-single-database"]
    assert list(g["core"]["hosts"]) == ["core-single-core"]
    assert list(g["net_sim"]["hosts"]) == ["core-single-nl6"]
    nodes = ["core-single-database", "core-single-core", "core-single-nl6"]
    assert list(g["olab_nodes"]["hosts"]) == nodes
    for h in inv["hosts"].values():
        args = shlex.split(h["ansible_ssh_common_args"])
        assert f"UserKnownHostsFile={KH}" in args
        proxy = [a for a in args if a.startswith("ProxyCommand=")]
        assert len(proxy) == 1 and proxy[0].endswith(f"-W %h:%p {cfg.jump_host}")
    assert inv["hosts"]["core-single-core"]["ansible_host"] == "192.0.2.101"
    assert inv["hosts"]["core-single-core"]["ansible_user"] == "olab"


def test_external_host_in_inventory(tmp_path):
    ext = {"loadgen": External("loadgen", "203.0.113.20", "lab", ["net_sim"], {"x": 1})}
    spec, alloc, cfg = _setup(tmp_path, ext)
    inv = build_inventory(spec, alloc, cfg, Path("/k"), KH)["all"]
    assert "loadgen" in inv["children"]["net_sim"]["hosts"]
    assert "loadgen" not in inv["children"]["olab_nodes"]["hosts"]
    h = inv["hosts"]["loadgen"]
    assert (h["ansible_host"], h["ansible_user"], h["x"]) == ("203.0.113.20", "lab", 1)
    assert "ProxyCommand=" in h["ansible_ssh_common_args"]


def test_endpoints_shape(tmp_path):
    spec, alloc, cfg = _setup(tmp_path)
    e = build_endpoints(spec, alloc, cfg)
    assert e["components"]["core"]["ports"]["web"] == 8443
    assert e["components"]["nl6"]["sim_network"] == "10.42.0.0/16"
    assert e["components"]["core"]["hosts"][0]["networks"]["db"] == "198.18.0.11"
    assert e["deployment"] == "core-single"


def test_endpoints_record_nl6_url_on_its_mgmt_address(tmp_path):
    """Without a gateway or monitor, nl6 is listed next to OpenNMS (#226)."""
    spec, alloc, cfg = _setup(tmp_path)
    e = build_endpoints(spec, alloc, cfg)
    nl6 = e["components"]["nl6"]
    assert nl6["urls"] == {"nl6": f"http://{nl6['hosts'][0]['mgmt']}:8080/"}
    assert "urls" in e["components"]["core"]
    assert "urls" not in e["components"]["database"]


def test_write_endpoints(tmp_path):
    spec, alloc, cfg = _setup(tmp_path)
    e = build_endpoints(spec, alloc, cfg)
    out = tmp_path / "out"
    write_endpoints(e, out)
    assert json.loads((out / "endpoints.json").read_text()) == e
    assert yaml.safe_load((out / "endpoints.yml").read_text()) == e


MONITORING = Path(__file__).parent / "fixtures" / "core-kafka-monitor.yml"
GOLDEN = Path(__file__).parent / "fixtures"
OUTSIDE = IPv4Address("203.0.113.77")


def _monitoring(tmp_path, spec_path=MONITORING):
    spec = load_spec(spec_path)
    cfg = load_config(EXAMPLE).provider("proxmox")
    return spec, allocate(spec, cfg, tmp_path), cfg


def _gateway(tmp_path, base=FIXTURE):
    return _monitoring(tmp_path, gateway_spec_file(tmp_path, base=base))


def test_inventory_reaches_lab_vms_through_the_gateway(tmp_path):
    spec, alloc, cfg = _gateway(tmp_path)
    inv = build_inventory(spec, alloc, cfg, Path("/k"), KH, IPv4Address("203.0.113.85"))
    core = inv["all"]["hosts"]["lab-core"]
    core_node = next(n for n in alloc.nodes if n.hostname == "lab-core")
    assert core["ansible_host"] == str(core_node.mgmt)
    assert core_node.mgmt in alloc.networks["mgmt"].cidr
    proxy = [a for a in shlex.split(core["ansible_ssh_common_args"]) if "ProxyCommand=" in a]
    assert len(proxy) == 1 and proxy[0].endswith("-W %h:%p olab@203.0.113.85")
    gw = inv["all"]["hosts"]["lab-gw"]
    assert gw["ansible_host"] == "203.0.113.85"
    assert "ProxyCommand" not in gw["ansible_ssh_common_args"]
    assert f"UserKnownHostsFile={KH}" in shlex.split(gw["ansible_ssh_common_args"])
    assert list(inv["all"]["children"]["gateway"]["hosts"]) == ["lab-gw"]


def test_inventory_external_keeps_config_jump_host(tmp_path):
    spec, alloc, cfg = _gateway(tmp_path)
    spec.external["loadgen"] = External("loadgen", "203.0.113.20", "lab", ["net_sim"], {})
    hosts = build_inventory(spec, alloc, cfg, Path("/k"), KH, outside=OUTSIDE)["all"]["hosts"]
    args = hosts["loadgen"]["ansible_ssh_common_args"]
    assert args.endswith("-W %h:%p root@pve.example.net'")
    assert "olab@203.0.113.77" not in args
    assert "olab@203.0.113.77" in hosts["lab-core"]["ansible_ssh_common_args"]


def test_inventory_without_monitoring_unchanged(tmp_path):
    # The golden file was rendered by the code before the monitoring VM became the jump host.
    spec, alloc, cfg = _setup(tmp_path)
    inv = build_inventory(spec, alloc, cfg, Path("/k"), KH)
    want = (GOLDEN / "core-single.inventory.json").read_text()
    assert json.dumps(inv, indent=2) + "\n" == want


def test_endpoints_without_monitoring(tmp_path):
    # Without a gateway or monitor, the Core carries the OpenNMS URL on its mgmt address (#197).
    spec, alloc, cfg = _setup(tmp_path)
    e = build_endpoints(spec, alloc, cfg)
    e["olab"] = "VERSION"
    want = (GOLDEN / "core-single.endpoints.json").read_text()
    assert json.dumps(e, indent=2) + "\n" == want


def test_endpoints_gateway_urls(tmp_path):
    spec, alloc, cfg = _gateway(tmp_path, MONITORING)
    spec.external["loadgen"] = External("loadgen", "203.0.113.20", "lab", ["net_sim"], {})
    e = build_endpoints(spec, alloc, cfg, outside=OUTSIDE)
    assert e["jump_host"] == "olab@203.0.113.77"
    gw = e["components"]["gw"]
    assert gw["hosts"][0]["outside"] == "203.0.113.77"
    assert "outside" not in e["components"]["monitor"]["hosts"][0]
    assert "outside" not in e["components"]["core"]["hosts"][0]
    assert gw["urls"] == {
        p: f"https://203.0.113.77/{p}/"
        for p in ("grafana", "prometheus", "pyroscope", "opennms", "nl6", "kafka", "pgadmin")
    }
    assert "urls" not in e["components"]["core"]
    assert "urls" not in e["components"]["monitor"]
    assert "logins" not in gw
    assert e["components"]["monitor"]["logins"] == {"grafana": "admin", "pgadmin": "admin@olab.lab"}
    assert "logins" not in e["components"]["core"]
    assert e["external"]["loadgen"]["jump_host"] == "root@pve.example.net"


def test_endpoints_gateway_lab_without_outside_gives_core_no_url(tmp_path):
    spec, alloc, cfg = _gateway(tmp_path, FIXTURE)
    assert "urls" not in build_endpoints(spec, alloc, cfg)["components"]["core"]


def test_endpoints_routed_lab_monitor_carries_urls(tmp_path):
    spec, alloc, cfg = _monitoring(tmp_path)
    mon = build_endpoints(spec, alloc, cfg)["components"]["monitor"]
    addr = mon["hosts"][0]["mgmt"]
    assert mon["urls"] == {
        p: f"https://{addr}/{p}/"
        for p in ("grafana", "prometheus", "pyroscope", "opennms", "nl6", "kafka", "pgadmin")
    }
    assert mon["logins"] == {"grafana": "admin", "pgadmin": "admin@olab.lab"}
    assert "urls" not in build_endpoints(spec, alloc, cfg)["components"]["core"]


def test_endpoints_gateway_urls_follow_the_spec(tmp_path):
    data = yaml.safe_load(MONITORING.read_text())
    comps = data["components"]
    for name in ("nl6", "kafka", "minion"):
        del comps[name]
    comps["core"]["networks"] = ["db"]
    comps["monitor"]["networks"] = ["db"]
    path = tmp_path / "spec.yml"
    path.write_text(yaml.safe_dump(data))
    spec, alloc, cfg = _gateway(tmp_path, path)
    urls = build_endpoints(spec, alloc, cfg, outside=OUTSIDE)["components"]["gw"]["urls"]
    assert list(urls) == ["grafana", "prometheus", "pyroscope", "opennms", "pgadmin"]
    assert "nl6" not in urls


def test_endpoints_logins_without_pgadmin(tmp_path):
    data = yaml.safe_load(MONITORING.read_text())
    comps = data["components"]
    for name in ("database", "core", "nl6", "minion"):
        del comps[name]
    comps["monitor"]["networks"] = ["msgbus"]
    path = tmp_path / "spec.yml"
    path.write_text(yaml.safe_dump(data))
    spec, alloc, cfg = _gateway(tmp_path, path)
    mon = build_endpoints(spec, alloc, cfg, outside=OUTSIDE)["components"]["monitor"]
    assert mon["logins"] == {"grafana": "admin"}


def test_pgadmin_login_matches_the_role():
    defaults = Path(__file__).parent.parent / "ansible/roles/olab_monitoring/defaults/main.yml"
    role = yaml.safe_load(defaults.read_text())
    assert role["olab_monitoring_pgadmin_email"] == PGADMIN_EMAIL


def test_lab_jump_host():
    cfg = load_config(EXAMPLE).provider("proxmox")
    assert lab_jump_host(cfg, None) == "root@pve.example.net"
    assert lab_jump_host(cfg, OUTSIDE) == "olab@203.0.113.77"


def test_monitored_group_only_with_monitoring(tmp_path):
    spec, alloc, cfg = _monitoring(tmp_path)
    groups = build_inventory(spec, alloc, cfg, Path("/k"), KH, outside=OUTSIDE)["all"]["children"]
    assert list(groups["monitored"]["hosts"]) == [n.hostname for n in alloc.nodes]
    spec, alloc, cfg = _setup(tmp_path / "single")
    assert "monitored" not in build_inventory(spec, alloc, cfg, Path("/k"), KH)["all"]["children"]


def _without_monitor(tmp_path):
    data = yaml.safe_load(MONITORING.read_text())
    del data["components"]["monitor"]
    path = tmp_path / "no-monitor.yml"
    path.write_text(yaml.safe_dump(data))
    return path


def test_endpoints_gateway_only_lab_lists_routed_apps(tmp_path):
    spec, alloc, cfg = _gateway(tmp_path, _without_monitor(tmp_path))
    urls = build_endpoints(spec, alloc, cfg, outside=OUTSIDE)["components"]["gw"]["urls"]
    assert list(urls) == ["opennms", "nl6"]
    rules = " ".join(r["rule"] for r in gateway_traefik(spec, alloc)["http"]["routers"].values())
    assert all(f"PathPrefix(`/{p}`)" in rules for p in urls)


def test_endpoints_of_an_ordinary_lab_are_not_a_measurement(tmp_path):
    spec, alloc, cfg = _setup(tmp_path)
    e = build_endpoints(spec, alloc, cfg)
    assert e["measurement"] is False
    assert "measurement_host" not in e


def test_endpoints_of_an_ordinary_vmware_lab_name_no_host(tmp_path):
    """`host` pins placement for any lab; only a measurement records it."""
    spec = load_spec(FIXTURE)
    cfg = replace(load_config(EXAMPLE).provider("vmware"), host="esx1.example.net")
    e = build_endpoints(spec, allocate(spec, cfg, tmp_path), cfg)
    assert e["measurement"] is False
    assert "measurement_host" not in e


def test_endpoints_record_a_measurement(tmp_path):
    spec = load_spec(FIXTURE)
    spec.measurement = True
    cfg = load_config(EXAMPLE).provider("proxmox")
    e = build_endpoints(spec, allocate(spec, cfg, tmp_path), cfg)
    assert e["measurement"] is True


def test_endpoints_of_a_measurement_on_vmware_name_the_host(tmp_path):
    spec = load_spec(FIXTURE)
    spec.measurement = True
    cfg = replace(load_config(EXAMPLE).provider("vmware"), host="esx1.example.net")
    e = build_endpoints(spec, allocate(spec, cfg, tmp_path), cfg)
    assert e["measurement"] is True
    assert e["measurement_host"] == "esx1.example.net"
