# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from pathlib import Path

import pytest

from olab.allocate import allocate
from olab.config import load_config
from olab.spec import SpecError, load_spec
from olab.wiring import host_vars, nic_name, routes

FIXTURE = Path(__file__).parent / "fixtures" / "core-single.yml"
EXAMPLE = Path(__file__).parent.parent / "docs" / "config.example.yml"


def _setup(tmp_path, provider="proxmox", mutate=None):
    spec = load_spec(FIXTURE)
    if mutate:
        mutate(spec)
    cfg = load_config(EXAMPLE).provider(provider)
    return spec, allocate(spec, cfg, tmp_path), cfg


def test_core_db_host(tmp_path):
    v = host_vars(*_setup(tmp_path)[:2])["core-single-core"]
    assert v["opennms_datasource_db_host"] == "198.18.0.10"
    assert v["opennms_version"] == "36.0.5"


def test_pg_hba(tmp_path):
    v = host_vars(*_setup(tmp_path)[:2])["core-single-database"]
    assert v["postgres_listen_addresses"] == "*"
    assert v["postgres_hba_permissions_v4"] == "198.18.0.0/24"
    assert v["pg_version"] == "18"


def test_nl6_interface(tmp_path):
    v = host_vars(*_setup(tmp_path)[:2])["core-single-nl6"]
    assert v["nl6_net_interface"] == "ens19"
    assert v["nl6_version"] == "0.37.1"


def test_nl6_interface_kvm(tmp_path):
    v = host_vars(*_setup(tmp_path, "kvm")[:2])["core-single-nl6"]
    assert v["nl6_net_interface"] == "enp2s0"


def test_nic_name():
    assert nic_name("proxmox", 0) == "ens18"
    assert nic_name("proxmox", 2) == "ens20"
    assert nic_name("kvm", 0) == "enp1s0"
    assert nic_name("kvm", 2) == "enp3s0"


def test_core_route(tmp_path):
    assert routes(*_setup(tmp_path)[:2])["core-single-core"] == [("10.42.0.0/16", "198.18.1.12")]


def test_route_honors_sim_network_override(tmp_path):
    def m(s):
        s.components["nl6"].vars["nl6_sim_network"] = "10.42.8.0/24"

    r = routes(*_setup(tmp_path, mutate=m)[:2])
    assert r["core-single-core"] == [("10.42.8.0/24", "198.18.1.12")]


def test_spec_vars_win(tmp_path):
    def m(s):
        s.components["core"].vars["opennms_datasource_db_host"] = "203.0.113.9"

    v = host_vars(*_setup(tmp_path, mutate=m)[:2])["core-single-core"]
    assert v["opennms_datasource_db_host"] == "203.0.113.9"


def test_core_without_database(tmp_path):
    def m(s):
        del s.components["database"]

    spec, alloc, _ = _setup(tmp_path, mutate=m)
    with pytest.raises(SpecError) as e:
        host_vars(spec, alloc)
    assert e.value.path == "components.core"
