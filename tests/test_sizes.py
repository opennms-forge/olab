# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import pytest

from olab.sizes import ResourceError, Size, format1_resources, parse_resources


def test_parses_cpu_and_memory():
    assert parse_resources({"cpu": 4, "memory": "16Gi"}) == Size(
        memory_mib=16384, vcpu=4, disk_gb=None
    )


def test_parses_disk():
    assert parse_resources({"cpu": 16, "memory": "48Gi", "disk": "120Gi"}) == Size(
        memory_mib=49152, vcpu=16, disk_gb=120
    )


def test_memory_in_mi_is_refused():
    # Memory is whole Gi, so no provider sees a size it may round or refuse.
    with pytest.raises(ResourceError, match="expected <n>Gi") as ei:
        parse_resources({"cpu": 1, "memory": "1536Mi"})
    assert ei.value.field == "memory"


@pytest.mark.parametrize(
    ("raw", "field", "match"),
    [
        ({"cpu": "500m", "memory": "4Gi"}, "cpu", "whole vCPUs"),
        ({"cpu": 1.5, "memory": "4Gi"}, "cpu", "whole vCPUs"),
        ({"cpu": True, "memory": "4Gi"}, "cpu", "whole vCPUs"),
        ({"cpu": 0, "memory": "4Gi"}, "cpu", "1 to 64"),
        ({"cpu": 65, "memory": "4Gi"}, "cpu", "1 to 64"),
        ({"cpu": 2, "memory": "4G"}, "memory", "write 4Gi"),
        ({"cpu": 2, "memory": "512M"}, "memory", "expected <n>Gi"),
        ({"cpu": 2, "memory": 4}, "memory", "write 4Gi"),
        ({"cpu": 2, "memory": True}, "memory", "expected <n>Gi$"),
        ({"cpu": 2, "memory": "4GiB"}, "memory", "expected <n>Gi$"),
        ({"cpu": 2, "memory": "4gi"}, "memory", "expected <n>Gi$"),
        ({"cpu": 2, "memory": "04Gi"}, "memory", "expected <n>Gi$"),
        ({"cpu": 2, "memory": "0Gi"}, "memory", "1Gi to 512Gi"),
        ({"cpu": 2, "memory": "513Gi"}, "memory", "1Gi to 512Gi"),
        ({"cpu": 2, "memory": "4Gi", "disk": "50G"}, "disk", "write 50Gi"),
        ({"cpu": 2, "memory": "4Gi", "disk": "500Mi"}, "disk", "<n>Gi"),
        ({"cpu": 2, "memory": "4Gi", "disk": "2049Gi"}, "disk", "1Gi to 2048Gi"),
    ],
)
def test_rejects_with_field_and_reason(raw, field, match):
    with pytest.raises(ResourceError, match=match) as ei:
        parse_resources(raw)
    assert ei.value.field == field


@pytest.mark.parametrize(
    ("name", "block"),
    [
        ("c2-m4", "{cpu: 2, memory: 4Gi}"),
        ("c16-m48-d120", "{cpu: 16, memory: 48Gi, disk: 120Gi}"),
    ],
)
def test_format1_resources(name, block):
    assert format1_resources(name) == block


def test_format1_resources_rejects_non_size():
    with pytest.raises(ValueError):
        format1_resources("xlarge")
