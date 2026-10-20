# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import re
from pathlib import Path

import olab

WRAPPER = Path(__file__).parent.parent / "bin" / "olab"


def test_wrapper_default_matches_package_version():
    m = re.search(r"^DEFAULT_VERSION=(\S+)$", WRAPPER.read_text(), re.MULTILINE)
    assert m, "bin/olab has no DEFAULT_VERSION"
    assert m.group(1) == olab.__version__
