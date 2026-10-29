# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import re
from pathlib import Path

from olab.spec import load_spec

CATALOG = Path(__file__).parent.parent / "catalog"


def test_catalog_specs_validate():
    specs = sorted(CATALOG.glob("*.yml"))
    assert specs, f"no specs in {CATALOG}"
    loaded = {p.stem: load_spec(p) for p in specs}
    for name, spec in loaded.items():
        assert spec.name == name, f"{name}.yml declares name {spec.name}"

    kinds = {(c.kind.name, c.version) for c in loaded["core-single"].components.values()}
    assert kinds == {("postgresql", "18"), ("opennms-core", "36.0.5"), ("nl6", "0.37.1")}


def test_core_single_nl6_matches_collection_pin():
    text = (CATALOG.parent / "ansible" / "requirements.yml").read_text()
    pin = re.search(r"labmonkeys-space/nl6\.git.*\n.*\n\s+version: [0-9a-f]{40}  # v(\S+)", text)
    assert pin, "labmonkeys.nl6 is not pinned to a release commit SHA with a # vX.Y.Z comment"
    nl6 = load_spec(CATALOG / "core-single.yml").components["nl6"]
    assert nl6.version == pin.group(1)
