# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
import shlex
from pathlib import Path

import yaml

from olab.allocate import allocate
from olab.config import load_config
from olab.endpoints import build_endpoints, write_endpoints
from olab.inventory import build_inventory
from olab.spec import External, load_spec

FIXTURE = Path(__file__).parent / "fixtures" / "core-single.yml"
EXAMPLE = Path(__file__).parent.parent / "docs" / "config.example.yml"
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
    assert e["components"]["core"]["ports"]["web"] == 8980
    assert e["components"]["nl6"]["sim_network"] == "10.42.0.0/16"
    assert e["components"]["core"]["hosts"][0]["networks"]["db"] == "198.18.0.11"
    assert e["deployment"] == "core-single"


def test_write_endpoints(tmp_path):
    spec, alloc, cfg = _setup(tmp_path)
    e = build_endpoints(spec, alloc, cfg)
    out = tmp_path / "out"
    write_endpoints(e, out)
    assert json.loads((out / "endpoints.json").read_text()) == e
    assert yaml.safe_load((out / "endpoints.yml").read_text()) == e
