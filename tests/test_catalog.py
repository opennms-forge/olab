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
    assert kinds == {("postgresql", "18"), ("opennms-core", "37.0.0"), ("nl6", "0.41.0")}
    kinds = {(c.kind.name, c.version) for c in loaded["core-minion-kafka"].components.values()}
    assert kinds == {
        ("postgresql", "18"),
        ("kafka", "4.4.0"),
        ("opennms-core", "37.0.0"),
        ("opennms-minion", "37.0.0"),
        ("nl6", "0.41.0"),
    }
    kinds = {(c.kind.name, c.version) for c in loaded["core-kafka-monitor"].components.values()}
    assert kinds == {
        ("postgresql", "18"),
        ("kafka", "4.4.0"),
        ("opennms-core", "37.0.0"),
        ("opennms-minion", "37.0.0"),
        ("nl6", "0.41.0"),
        ("monitoring", "1"),
    }
    flows = loaded["core-sentinel-flows"]
    assert {(c.kind.name, c.version) for c in flows.components.values()} == {
        ("postgresql", "18"),
        ("kafka", "4.4.0"),
        ("elasticsearch", "8.18.2"),
        ("victoriametrics", "1.155.0"),
        ("opennms-core", "37.0.0"),
        ("opennms-sentinel", "37.0.0"),
        ("opennms-minion", "37.0.0"),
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


def test_catalog_nl6_matches_collection_pin():
    """Every catalog nl6, on a VM or in a container, runs the release the collection pins."""
    text = (CATALOG.parent / "ansible" / "requirements.yml").read_text()
    pin = re.search(r"labmonkeys-space/nl6\.git.*\n.*\n\s+version: [0-9a-f]{40}  # v(\S+)", text)
    assert pin, "labmonkeys.nl6 is not pinned to a release commit SHA with a # vX.Y.Z comment"
    versions = {
        f"{path.name}: {comp.name}": comp.version
        for path in sorted(CATALOG.glob("*.yml"))
        for comp in load_spec(path).components.values()
        if comp.kind.name == "nl6"
    }
    assert any(name.startswith("compose-") for name in versions)
    assert versions == dict.fromkeys(versions, pin.group(1))


def test_catalog_horizon_meets_the_collection_floor():
    """ansible-opennms v0.19.0 refuses Horizon below 37.0.0 before it installs anything.
    Compose specs do not use the collection, but follow the same release."""
    for path in sorted(CATALOG.glob("*.yml")):
        for name, comp in load_spec(path).components.items():
            if comp.kind.name.startswith("opennms-"):
                major = int(comp.version.split(".")[0])
                assert major >= 37, f"{path.name}: {name} runs Horizon {comp.version}"


def test_catalog_opennms_memory_meets_the_heap_floor():
    """The opennms_jvm_heap role keeps 2 GiB outside the heap and stops a deploy whose heap
    falls below 2 GiB on a Core or 1 GiB on a Minion or Sentinel. A guest sees less memory
    than it is assigned, so each needs 1 GiB more than that sum."""
    floor = {"opennms-core": 5, "opennms-minion": 4, "opennms-sentinel": 4}
    for path in sorted(CATALOG.glob("*.yml")):
        for name, comp in load_spec(path).components.items():
            gib = comp.size.memory_mib / 1024
            assert gib >= floor.get(comp.kind.name, 0), f"{path.name}: {name} has {gib:g} GiB"
