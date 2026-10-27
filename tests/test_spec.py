# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
from pathlib import Path

import pytest

from olab.spec import SpecError, load_spec
from tests.helpers import write_modified

FIXTURE = Path(__file__).parent / "fixtures" / "core-single.yml"


def _load_modified(tmp_path, mutate):
    return load_spec(write_modified(tmp_path, mutate))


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


def test_loads_parsed_size():
    spec = load_spec(FIXTURE)
    core = spec.components["core"]
    assert (core.size.memory_mib, core.size.vcpu, core.size.disk_gb) == (16384, 4, None)


def test_size_with_disk(tmp_path):
    def m(d):
        d["components"]["core"]["size"] = "c4-m16-d80"

    assert _load_modified(tmp_path, m).components["core"].size.disk_gb == 80


def test_bad_size_names_path_and_form(tmp_path):
    def m(d):
        d["components"]["core"]["size"] = "xlarge"

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == "components.core.size"
    assert "'xlarge' does not match" in ei.value.message


def test_out_of_bounds_size_names_bound(tmp_path):
    def m(d):
        d["components"]["core"]["size"] = "c0-m16"

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == "components.core.size"
    assert ei.value.message == "'c0-m16': cores must be 1 to 64"


def test_disk_gb_field_is_rejected(tmp_path):
    def m(d):
        d["components"]["core"]["disk_gb"] = 80

    assert _path_of(tmp_path, m) == "components.core.disk_gb"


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


def test_kinds():
    from olab.kinds import KINDS

    assert KINDS["nl6"].routed_cidr_default == "10.42.0.0/16"
    assert KINDS["opennms-core"].default_disk_gb == 40


def test_error_str_shows_path_and_message():
    e = SpecError("a.b", "boom")
    assert "a.b" in str(e)
    assert "boom" in str(e)
