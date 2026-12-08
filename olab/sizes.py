# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Parse a component's `resources` mapping, such as `{cpu: 4, memory: 16Gi, disk: 120Gi}`.

`cpu` is the vCPU count, `memory` and `disk` (the root disk) are whole `<n>Gi`.
`Gi` is the Kubernetes binary suffix. `G` is refused, since Kubernetes reads it as decimal.
`Mi` is refused too: whole GiB never needs rounding to a provider's memory granularity.
Without `disk` the component kind's default disk applies.
Bounds: cpu 1 to 64, memory 1Gi to 512Gi, disk 1Gi to 2048Gi.

`format1_resources` translates a format 1 size name such as `c4-m16` for the error that
rejects a format 1 spec, and goes when that error does.
"""

import re
from dataclasses import dataclass

CORES = (1, 64)
MEMORY_GIB = (1, 512)
DISK_GIB = (1, 2048)

_QUANTITY = re.compile(r"(0|[1-9][0-9]*)([A-Za-z]*)")

_INT = r"(?:0|[1-9][0-9]*)"
_NAME = re.compile(rf"c({_INT})-m({_INT})(?:-d({_INT}))?")


@dataclass(frozen=True)
class Size:
    memory_mib: int
    vcpu: int
    disk_gb: int | None


class ResourceError(ValueError):
    """A bad value in `resources`. `field` is the key: cpu, memory or disk."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def _cpu(value: object) -> int:
    # bool is an int in Python, and `cpu: true` is not one vCPU.
    if not isinstance(value, int) or isinstance(value, bool):
        raise ResourceError("cpu", f"{value!r}: a VM has whole vCPUs, write an integer such as 2")
    lo, hi = CORES
    if not lo <= value <= hi:
        raise ResourceError("cpu", f"{value!r}: must be {lo} to {hi}")
    return value


def _gib(field: str, value: object, bounds: tuple[int, int]) -> int:
    """Return `value`, written `<n>Gi`, as a number of GiB within `bounds`."""
    if isinstance(value, int) and not isinstance(value, bool):
        raise ResourceError(field, f"{value!r}: needs a unit, write {value}Gi")
    m = _QUANTITY.fullmatch(value) if isinstance(value, str) else None
    if m is not None and m[2] == "G":
        raise ResourceError(field, f"{value!r}: G is a decimal unit, write {m[1]}Gi")
    if m is None or m[2] != "Gi":
        raise ResourceError(field, f"{value!r}: expected <n>Gi")
    lo, hi = bounds
    if not lo <= int(m[1]) <= hi:
        raise ResourceError(field, f"{value!r}: must be {lo}Gi to {hi}Gi")
    return int(m[1])


def parse_resources(raw: dict) -> Size:
    """Return the Size for a shape-checked `resources` mapping, or raise ResourceError."""
    vcpu = _cpu(raw["cpu"])
    memory = _gib("memory", raw["memory"], MEMORY_GIB)
    disk = _gib("disk", raw["disk"], DISK_GIB) if "disk" in raw else None
    return Size(memory_mib=memory * 1024, vcpu=vcpu, disk_gb=disk)


def format1_resources(name: str) -> str:
    """Return the format 2 `resources` block, in flow style, for a format 1 size name.

    Raises ValueError when `name` is not one. Bounds are left to `parse_resources`.
    """
    m = _NAME.fullmatch(name)
    if m is None:
        raise ValueError(f"{name!r} is not a format 1 size")
    disk = f", disk: {m[3]}Gi" if m[3] is not None else ""
    return f"{{cpu: {m[1]}, memory: {m[2]}Gi{disk}}}"
