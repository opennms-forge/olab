# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Parse a size name `c<cores>-m<GiB>[-d<GiB>]` such as `c4-m16` or `c16-m48-d120`.

`c` is the vCPU count, `m` the memory in GiB, `d` the root disk in GiB.
Without `-d` the component kind's default disk applies.
Bounds: cores 1 to 64, memory 1 to 512 GiB, disk 1 to 2048 GiB.
"""

import re
from dataclasses import dataclass

CORES = (1, 64)
MEMORY_GIB = (1, 512)
DISK_GIB = (1, 2048)

_FORM = "c<cores>-m<GiB>[-d<GiB>]"
_INT = r"(?:0|[1-9][0-9]*)"
_NAME = re.compile(rf"c({_INT})-m({_INT})(?:-d({_INT}))?")


@dataclass(frozen=True)
class Size:
    memory_mib: int
    vcpu: int
    disk_gb: int | None


def _bounded(name: str, what: str, value: int, bounds: tuple[int, int]) -> int:
    lo, hi = bounds
    if not lo <= value <= hi:
        raise ValueError(f"{name!r}: {what} must be {lo} to {hi}")
    return value


def parse_size(name: str) -> Size:
    """Return the Size for `name`, or raise ValueError naming the expected form or bound."""
    m = _NAME.fullmatch(name)
    if m is None:
        raise ValueError(f"{name!r} is not a size name, expected {_FORM}")
    cores = _bounded(name, "cores", int(m[1]), CORES)
    memory = _bounded(name, "memory GiB", int(m[2]), MEMORY_GIB)
    disk = _bounded(name, "disk GiB", int(m[3]), DISK_GIB) if m[3] is not None else None
    return Size(memory_mib=memory * 1024, vcpu=cores, disk_gb=disk)
