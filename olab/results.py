# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""The result of one check, which `olab check`, the gate and the setup wizard report.

It imports nothing from olab, so every module that runs a check can use it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class CheckResult:
    key: str
    status: Literal["pass", "warn", "fail"]
    message: str


def key(provider: str, suffix: str) -> str:
    """Return the config path of `suffix` under the provider's section."""
    return f"providers.{provider}.{suffix}"


def failed(results: list[CheckResult]) -> list[CheckResult]:
    """Return the results that failed, in their order."""
    return [r for r in results if r.status == "fail"]
