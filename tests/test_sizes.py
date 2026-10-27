# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import pytest

from olab.sizes import Size, parse_size


def test_parses_cores_and_memory():
    assert parse_size("c4-m16") == Size(memory_mib=16384, vcpu=4, disk_gb=None)


def test_parses_disk():
    assert parse_size("c16-m48-d120") == Size(memory_mib=49152, vcpu=16, disk_gb=120)


@pytest.mark.parametrize(
    "name",
    [
        "C4-M16",
        "c4",
        "m16-c4",
        "c4-m16-d40-x1",
        "c4-m16-",
        "c4-m16gb",
        "xlarge",
        "",
        "c04-m16",
        "c\u0664-m16",
    ],
)
def test_rejects_bad_grammar(name):
    with pytest.raises(ValueError, match=r"c<cores>-m<GiB>\[-d<GiB>\]"):
        parse_size(name)


@pytest.mark.parametrize(
    ("name", "bound"),
    [
        ("c0-m16", "1 to 64"),
        ("c65-m16", "1 to 64"),
        ("c4-m0", "1 to 512"),
        ("c4-m513", "1 to 512"),
        ("c4-m16-d0", "1 to 2048"),
        ("c4-m16-d2049", "1 to 2048"),
    ],
)
def test_rejects_out_of_bounds(name, bound):
    with pytest.raises(ValueError, match=bound):
        parse_size(name)
