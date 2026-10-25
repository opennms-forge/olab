# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from pathlib import Path

import pytest
import yaml

from olab.spec import SpecError, load_spec

FIXTURE = Path(__file__).parent / "fixtures" / "core-single.yml"


def _load_modified(tmp_path, mutate):
    data = yaml.safe_load(FIXTURE.read_text())
    mutate(data)
    p = tmp_path / "spec.yml"
    p.write_text(yaml.safe_dump(data))
    return load_spec(p)


def _path_of(tmp_path, mutate):
    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, mutate)
    return ei.value.path


def test_loads_core_single():
    spec = load_spec(FIXTURE)
    assert list(spec.components) == ["database", "core", "nl6"]
    assert spec.components["core"].kind.name == "opennms-core"
    assert spec.components["core"].version == "36.0.5"
    assert spec.components["core"].count == 1
    assert spec.components["core"].routes[0].via == "nl6"
    assert spec.networks == ["db", "sim"]


def test_unknown_kind(tmp_path):
    def m(d):
        d["components"]["database"]["kind"] = "mysql"

    assert _path_of(tmp_path, m) == "components.database.kind"


def test_unknown_size(tmp_path):
    def m(d):
        d["components"]["core"]["size"] = "huge"

    assert _path_of(tmp_path, m) == "components.core.size"


def test_unknown_route_target(tmp_path):
    def m(d):
        d["components"]["core"]["routes"] = [{"via": "nl7"}]

    assert _path_of(tmp_path, m) == "components.core.routes[0].via"


def test_mgmt_not_listable(tmp_path):
    def m(d):
        d["components"]["core"]["networks"] = ["mgmt"]

    assert _path_of(tmp_path, m) == "components.core.networks[0]"


def test_bad_name(tmp_path):
    def m(d):
        d["name"] = "First_Lab"

    assert _path_of(tmp_path, m) == "name"


def test_version_required(tmp_path):
    def m(d):
        del d["components"]["nl6"]["version"]

    assert _path_of(tmp_path, m) == "components.nl6.version"


def test_numeric_version_rejected(tmp_path):
    def m(d):
        d["components"]["database"]["version"] = 18

    assert _path_of(tmp_path, m) == "components.database.version"


def test_non_mapping_top_level(tmp_path):
    p = tmp_path / "s.yml"
    p.write_text("- a\n- b\n")
    with pytest.raises(SpecError) as ei:
        load_spec(p)
    assert ei.value.path == ""


def test_post_deploy_resolves_against_spec_dir(tmp_path):
    spec = _load_modified(tmp_path, lambda d: d.update(post_deploy=["extra/x.yml"]))
    assert spec.post_deploy == [tmp_path / "extra" / "x.yml"]


def test_route_with_no_shared_network(tmp_path):
    def m(d):
        d["components"]["nl6"]["networks"] = ["other"]

    assert _path_of(tmp_path, m) == "components.core.routes[0].via"


def test_sizes_and_kinds():
    from olab.kinds import KINDS
    from olab.sizes import SIZES

    assert SIZES["xlarge"] == (16384, 4)
    assert SIZES["xxxlarge-mem48"] == (49152, 16)
    assert KINDS["nl6"].routed_cidr_default == "10.42.0.0/16"
    assert KINDS["opennms-core"].default_disk_gb == 40


def test_error_str_shows_path_and_message():
    e = SpecError("a.b", "boom")
    assert "a.b" in str(e)
    assert "boom" in str(e)
