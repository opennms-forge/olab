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
    assert kinds == {("postgresql", "18"), ("opennms-core", "36.0.6"), ("nl6", "0.41.0")}
    kinds = {(c.kind.name, c.version) for c in loaded["core-minion-kafka"].components.values()}
    assert kinds == {
        ("postgresql", "18"),
        ("kafka", "4.4.0"),
        ("opennms-core", "36.0.6"),
        ("opennms-minion", "36.0.6"),
        ("nl6", "0.41.0"),
    }
    kinds = {(c.kind.name, c.version) for c in loaded["core-kafka-monitor"].components.values()}
    assert kinds == {
        ("postgresql", "18"),
        ("kafka", "4.4.0"),
        ("opennms-core", "36.0.6"),
        ("opennms-minion", "36.0.6"),
        ("nl6", "0.41.0"),
        ("monitoring", "1"),
    }
    flows = loaded["core-sentinel-flows"]
    assert {(c.kind.name, c.version) for c in flows.components.values()} == {
        ("postgresql", "18"),
        ("kafka", "4.4.0"),
        ("elasticsearch", "8.18.2"),
        ("victoriametrics", "1.155.0"),
        ("opennms-core", "36.0.6"),
        ("opennms-sentinel", "36.0.6"),
        ("opennms-minion", "36.0.6"),
        ("nl6", "0.41.0"),
        ("monitoring", "1"),
        ("gateway", "1"),
    }
    assert flows.components["database"].size.disk_gb == 50
    gateway = loaded["core-kafka-gateway"]
    kinds = [c.kind.name for c in gateway.components.values()]
    assert kinds.count("gateway") == 1
    assert kinds.count("monitoring") == 1
    assert all(c.outside is None for c in loaded["core-kafka-monitor"].components.values())


def test_every_catalog_spec_has_an_identical_fixture():
    for spec in sorted(CATALOG.glob("*.yml")):
        fixture = CATALOG.parent / "tests" / "fixtures" / spec.name
        assert fixture.exists(), f"{fixture} is missing"
        assert fixture.read_text() == spec.read_text(), f"{fixture} differs from {spec}"


def test_catalog_specs_are_listed_in_the_docs():
    page = CATALOG.parent / "website" / "docs" / "build-your-own-lab" / "catalog.md"
    text = page.read_text()
    for spec in CATALOG.glob("*.yml"):
        assert f"catalog/{spec.name}" in text


def test_core_single_nl6_matches_collection_pin():
    text = (CATALOG.parent / "ansible" / "requirements.yml").read_text()
    pin = re.search(r"labmonkeys-space/nl6\.git.*\n.*\n\s+version: [0-9a-f]{40}  # v(\S+)", text)
    assert pin, "labmonkeys.nl6 is not pinned to a release commit SHA with a # vX.Y.Z comment"
    nl6 = load_spec(CATALOG / "core-single.yml").components["nl6"]
    assert nl6.version == pin.group(1)
