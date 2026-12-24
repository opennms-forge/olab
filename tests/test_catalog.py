# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import re
from pathlib import Path

import pytest

from olab.compose import check_spec
from olab.kinds import VM_PROVIDERS
from olab.spec import SpecError, check_provider, load_spec

CATALOG = Path(__file__).parent.parent / "catalog"
SPECS = sorted(CATALOG.glob("*.yml"))

# The opennms_jvm_heap role keeps 2 GiB outside the heap and stops a deploy whose heap falls
# below 2 GiB on a Core or 1 GiB on a Minion or Sentinel. A guest sees less memory than it is
# assigned, so each needs 1 GiB more than that sum.
VM_MEMORY_FLOOR_GIB = {"opennms-core": 5, "opennms-minion": 4, "opennms-sentinel": 4}


def _runs_on_vms(spec):
    """Every VM provider runs each kind, and each node meets the role's memory floor."""
    try:
        for provider in VM_PROVIDERS:
            check_provider(spec, provider)
    except SpecError:
        return False
    return all(
        comp.size.memory_mib / 1024 >= VM_MEMORY_FLOOR_GIB.get(comp.kind.name, 0)
        for comp in spec.components.values()
    )


def _runs_on_compose(spec):
    try:
        check_spec(spec)
    except SpecError:
        return False
    return True


def test_catalog_specs_validate():
    specs = sorted(CATALOG.glob("*.yml"))
    assert specs, f"no specs in {CATALOG}"
    loaded = {p.stem: load_spec(p) for p in specs}
    for name, spec in loaded.items():
        assert spec.name == name, f"{name}.yml declares name {spec.name}"

    kinds = {(c.kind.name, c.version) for c in loaded["core"].components.values()}
    assert kinds == {("postgresql", "18"), ("opennms-core", "37.0.0"), ("nl6", "0.42.0")}
    kinds = {(c.kind.name, c.version) for c in loaded["minion"].components.values()}
    assert kinds == {
        ("postgresql", "18"),
        ("kafka", "4.4.0"),
        ("opennms-core", "37.0.0"),
        ("opennms-minion", "37.0.0"),
        ("nl6", "0.42.0"),
    }
    kinds = {(c.kind.name, c.version) for c in loaded["vm-minion-monitor"].components.values()}
    assert kinds == {
        ("postgresql", "18"),
        ("kafka", "4.4.0"),
        ("opennms-core", "37.0.0"),
        ("opennms-minion", "37.0.0"),
        ("nl6", "0.42.0"),
        ("monitoring", "1"),
    }
    flows = loaded["vm-flows-sentinel-gw"]
    assert {(c.kind.name, c.version) for c in flows.components.values()} == {
        ("postgresql", "18"),
        ("kafka", "4.4.0"),
        ("elasticsearch", "8.18.2"),
        ("victoriametrics", "1.155.0"),
        ("opennms-core", "37.0.0"),
        ("opennms-sentinel", "37.0.0"),
        ("opennms-minion", "37.0.0"),
        ("nl6", "0.42.0"),
        ("monitoring", "1"),
        ("gateway", "1"),
    }
    assert flows.components["database"].size.disk_gb == 50
    gateway = loaded["vm-minion-gw"]
    kinds = [c.kind.name for c in gateway.components.values()]
    assert kinds.count("gateway") == 1
    assert kinds.count("monitoring") == 1
    assert all(c.outside is None for c in loaded["vm-minion-monitor"].components.values())


@pytest.mark.parametrize("path", SPECS, ids=lambda p: p.stem)
def test_catalog_prefix_says_where_the_spec_runs(path):
    spec = load_spec(path)
    prefix = next((p for p in ("vm-", "compose-") if path.stem.startswith(p)), "")
    assert _runs_on_vms(spec) is (prefix != "compose-")
    assert _runs_on_compose(spec) is (prefix != "vm-")


def test_catalog_readme_table_matches_the_specs():
    """One row per spec: where it runs, its nodes and the sum of their resources."""
    rows = {}
    for line in (CATALOG / "README.md").read_text().splitlines():
        if m := re.match(r"\| \[`(\S+)`\]\((\S+)\) \|", line):
            assert m[2] == f"{m[1]}.yml"
            rows[m[1]] = [cell.strip() for cell in line.strip("|").split("|")][2:]
    want = {}
    for path in SPECS:
        spec = load_spec(path)
        comps = spec.components.values()
        disk = sum((c.size.disk_gb or c.kind.default_disk_gb) * c.count for c in comps)
        want[path.stem] = [
            "yes" if _runs_on_vms(spec) else "no",
            "yes" if _runs_on_compose(spec) else "no",
            str(sum(c.count for c in comps)),
            str(sum(c.size.vcpu * c.count for c in comps)),
            f"{sum(c.size.memory_mib * c.count for c in comps) / 1024:g} GiB",
            f"{disk} GiB",
        ]
    assert rows == want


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
    assert versions == dict.fromkeys(versions, pin.group(1))


def test_catalog_horizon_meets_the_collection_floor():
    """ansible-opennms v0.19.0 refuses Horizon below 37.0.0 before it installs anything.
    Specs that run on Compose only do not use the collection, but follow the same release."""
    for path in sorted(CATALOG.glob("*.yml")):
        for name, comp in load_spec(path).components.items():
            if comp.kind.name.startswith("opennms-"):
                major = int(comp.version.split(".")[0])
                assert major >= 37, f"{path.name}: {name} runs Horizon {comp.version}"
