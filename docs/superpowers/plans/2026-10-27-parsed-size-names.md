# Parsed Size Names Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the fixed ten-entry size table with a parsed size name `c<cores>-m<GiB>[-d<GiB>]` and drop the separate `disk_gb` field.

**Architecture:** `olab/sizes.py` becomes a parser that turns the name into a `Size` dataclass. `spec.py` calls it while loading and stores the `Size` on the component. `tofu.py` reads memory, vCPU and disk from it. The OpenTofu roots keep receiving `memory_mib`, `vcpu` and `disk_gb` as separate numbers and do not change.

**Tech Stack:** Python 3.12+, pytest, jsonschema, uv.

**Spec:** Agreed in chat on 2026-10-27, summarized here.

- `size` is `c<cores>-m<GiB>` with an optional `-d<GiB>` suffix, parts in that order, lowercase, integers only. Examples: `c2-m4`, `c4-m16`, `c16-m48-d120`.
- `c` is the vCPU count. `m` is memory in GiB, passed to the provider as MiB. `d` is the root disk in GiB; when absent the kind default applies (40 for `opennms-core`, 20 otherwise).
- Bounds: cores 1 to 64, memory 1 to 512 GiB, disk 1 to 2048 GiB. A name outside the grammar or the bounds is a `SpecError` at `components.<name>.size`.
- The size table, the `disk_gb` component field and the old tier names go away with no compatibility shim.
- NICs keep coming from `networks`. The provider roots and their variables do not change.
- The catalog spec and its fixture copy move from `small` to `c2-m4` and from `xlarge` to `c4-m16`. `docs/plans/` stays as written.

## Global Constraints

- Every new source file starts with `# Copyright 2026 Ronny Trommer <ronny@no42.org>` and `# SPDX-License-Identifier: Apache-2.0`.
- `tests/fixtures/core-single.yml` must stay byte-identical to `catalog/core-single.yml`.
- Commits use Conventional Commits, `git commit -s`, and the `Assisted-by: ClaudeCode:claude-fable-5-1` trailer before `Signed-off-by`.
- `make check` is the gate before the PR.
- Documentation addresses only in tests and docs (`make check-identifiers`).

## Review Focus

1. `size: C4-M16` (uppercase) must be rejected, not silently accepted. Test in Task 1.
2. `size: c4-m16-d0` and `size: c0-m16` must be rejected by the bounds, with the message naming the bound. Test in Task 1.
3. `size: c4-m16-d40-x1` (trailing junk) must be rejected. Test in Task 1.
4. A spec that still sets `disk_gb` must fail at `components.<name>` through the schema's `additionalProperties: false`, not be ignored. Test in Task 2.
5. A component that omits `-d` must still get the kind default disk in the rendered OpenTofu vars. Test in Task 3.

---

### Task 1: Size parser

**Files:**
- Rewrite: `olab/sizes.py`
- Create: `tests/test_sizes.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class Size: memory_mib: int; vcpu: int; disk_gb: int | None` and `def parse_size(name: str) -> Size`, raising `ValueError` with a message that starts with the offending name and states the expected form `c<cores>-m<GiB>[-d<GiB>]` or the violated bound.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_sizes.py (with the SPDX header)
import pytest

from olab.sizes import Size, parse_size


def test_parses_cores_and_memory():
    assert parse_size("c4-m16") == Size(memory_mib=16384, vcpu=4, disk_gb=None)


def test_parses_disk():
    assert parse_size("c16-m48-d120") == Size(memory_mib=49152, vcpu=16, disk_gb=120)


@pytest.mark.parametrize(
    "name",
    ["C4-M16", "c4", "m16-c4", "c4-m16-d40-x1", "c4-m16-", "c4-m16gb", "xlarge", ""],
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_sizes.py -v`
Expected: FAIL with `ImportError: cannot import name 'Size'`

- [ ] **Step 3: Rewrite `olab/sizes.py`**

Replace the module with the header, a module docstring that states the grammar and bounds, the `Size` dataclass and `parse_size(name: str) -> Size`. Match with `re.fullmatch(r"c(\d+)-m(\d+)(?:-d(\d+))?", name)`. Keep the bounds as module constants `CORES = (1, 64)`, `MEMORY_GIB = (1, 512)`, `DISK_GIB = (1, 2048)` and check each part against its pair, so the message can say for example `c0-m16: cores must be 1 to 64`. Memory in MiB is `gib * 1024`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_sizes.py -v`
Expected: PASS, 16 tests

- [ ] **Step 5: Commit**

```bash
git add olab/sizes.py tests/test_sizes.py
git commit -s -m "feat(sizes): parse c<cores>-m<GiB>[-d<GiB>] size names" -m "Assisted-by: ClaudeCode:claude-fable-5-1"
```

---

### Task 2: Spec loads parsed sizes and drops `disk_gb`

**Files:**
- Modify: `olab/spec.py:21` (import), `olab/spec.py:56-58` (Component fields), `olab/spec.py:133-136` (validation), `olab/spec.py:150-160` (construction)
- Modify: `olab/schema/spec-v1.json:34` (remove `disk_gb`)
- Modify: `catalog/core-single.yml` and `tests/fixtures/core-single.yml` (sizes)
- Modify: `tests/test_spec.py:44-48`, `tests/test_spec.py:106-113`

**Interfaces:**
- Consumes: `parse_size`, `Size` from Task 1.
- Produces: `Component.size: Size` (was `str`), `Component.disk_gb` removed. Task 3 reads `comp.size.memory_mib`, `comp.size.vcpu`, `comp.size.disk_gb`.

- [ ] **Step 1: Update the catalog and its fixture**

In both `catalog/core-single.yml` and `tests/fixtures/core-single.yml` change `size: small` to `size: c2-m4` (two places) and `size: xlarge` to `size: c4-m16`. Verify with `diff catalog/core-single.yml tests/fixtures/core-single.yml` printing nothing.

- [ ] **Step 2: Write the failing tests**

Replace `test_unknown_size` and `test_sizes_and_kinds` in `tests/test_spec.py` with:

```python
def test_loads_parsed_size():
    spec = load_spec(FIXTURE)
    core = spec.components["core"]
    assert (core.size.memory_mib, core.size.vcpu, core.size.disk_gb) == (16384, 4, None)


def test_size_with_disk(tmp_path):
    def m(d):
        d["components"]["core"]["size"] = "c4-m16-d80"

    assert _load_modified(tmp_path, m).components["core"].size.disk_gb == 80


def test_bad_size_names_path_and_form(tmp_path):
    def m(d):
        d["components"]["core"]["size"] = "xlarge"

    with pytest.raises(SpecError) as ei:
        _load_modified(tmp_path, m)
    assert ei.value.path == "components.core.size"
    assert "c<cores>-m<GiB>[-d<GiB>]" in ei.value.message


def test_disk_gb_field_is_rejected(tmp_path):
    def m(d):
        d["components"]["core"]["disk_gb"] = 80

    assert _path_of(tmp_path, m).startswith("components.core")


def test_kinds():
    from olab.kinds import KINDS

    assert KINDS["nl6"].routed_cidr_default == "10.42.0.0/16"
    assert KINDS["opennms-core"].default_disk_gb == 40
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `uv run pytest tests/test_spec.py -v`
Expected: `test_loads_parsed_size`, `test_size_with_disk`, `test_bad_size_names_path_and_form` and `test_disk_gb_field_is_rejected` FAIL. `test_loads_core_single` may also fail until Step 4.

- [ ] **Step 4: Implement**

In `olab/spec.py`: import `Size, parse_size` instead of `SIZES`; change `Component.size` to `Size` and delete `disk_gb`; replace the `raw["size"] not in SIZES` block with a `try: size = parse_size(raw["size"]) except ValueError as e: raise SpecError(f"{base}.size", str(e)) from None`; pass `size=size` and drop `disk_gb=` in the constructor. In `olab/schema/spec-v1.json` delete the `disk_gb` property line.

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_spec.py tests/test_sizes.py -v`
Expected: PASS. `tests/test_tofu.py` is expected to fail until Task 3.

- [ ] **Step 6: Commit**

```bash
git add olab/spec.py olab/schema/spec-v1.json catalog/core-single.yml tests/fixtures/core-single.yml tests/test_spec.py
git commit -s -m "feat(spec): size is a parsed name, drop disk_gb" -m "Assisted-by: ClaudeCode:claude-fable-5-1"
```

---

### Task 3: Tofu renders from the parsed size

**Files:**
- Modify: `olab/tofu.py:19` (import), `olab/tofu.py:129-134`
- Modify: `tests/test_tofu.py:41`, `tests/test_tofu.py:76-77`

**Interfaces:**
- Consumes: `Component.size: Size` from Task 2.
- Produces: unchanged `nodes[key]["memory_mib" | "vcpu" | "disk_gb"]` for the OpenTofu roots.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_tofu.py`, next to `test_render_core_single_proxmox`:

```python
def test_size_disk_overrides_kind_default(tmp_path):
    data = yaml.safe_load(FIXTURE.read_text())
    data["components"]["core"]["size"] = "c4-m16-d80"
    p = tmp_path / "spec.yml"
    p.write_text(yaml.safe_dump(data))
    v = _render(tmp_path, spec_file=p)
    assert v["nodes"]["core"]["disk_gb"] == 80
```

Import `yaml` if the file does not already. The existing assertion at line 41 (`(16384, 4, 40)`) and lines 76-77 (database and nl6 at 20) stay and cover the kind default.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_tofu.py -v`
Expected: FAIL with `ImportError: cannot import name 'SIZES'`

- [ ] **Step 3: Implement**

In `olab/tofu.py` drop the `SIZES` import and replace the two lines that compute `memory_mib, vcpu` and `disk_gb` with reads of `comp.size.memory_mib`, `comp.size.vcpu` and `comp.size.disk_gb or comp.kind.default_disk_gb`.

- [ ] **Step 4: Run the full suite**

Run: `uv run pytest -q`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add olab/tofu.py tests/test_tofu.py
git commit -s -m "feat(tofu): read memory, vcpu and disk from the parsed size" -m "Assisted-by: ClaudeCode:claude-fable-5-1"
```

---

### Task 4: Docs and gate

**Files:**
- Modify: `docs/spec-reference.md:12-19` (example), `docs/spec-reference.md:47-49` (fields table), `docs/spec-reference.md:72-85` (Sizes section)
- Modify: `README.md:137`

- [ ] **Step 1: Update the spec reference**

Example block: same renames as the catalog. Fields table: `size` row reads `Size name, see below.`; delete the `disk_gb` row. Replace the `### Sizes` table with prose, one sentence per line, that states the grammar `c<cores>-m<GiB>[-d<GiB>]`, what each part means, the three bounds, the kind default for a missing `-d`, and the three examples `c2-m4`, `c4-m16`, `c16-m48-d120`. Mention that the old tier names are not accepted.

- [ ] **Step 2: Update the README example**

`README.md:137`: `size: xlarge` becomes `size: c4-m16`.

- [ ] **Step 3: Run the gate**

Run: `make check`
Expected: exits 0. Also run `grep -rn "xlarge\|disk_gb" olab tests docs README.md catalog --include='*.py' --include='*.md' --include='*.yml' --include='*.json' | grep -v docs/plans` and expect only `providers/` hits, which are the unchanged OpenTofu variable names, or no output.

- [ ] **Step 4: Commit**

```bash
git add docs/spec-reference.md README.md
git commit -s -m "docs: describe parsed size names" -m "Assisted-by: ClaudeCode:claude-fable-5-1"
```

- [ ] **Step 5: Open the PR**

Branch from `main` before Task 1 (`git switch -c feat/parsed-size-names`). After Task 4, file an issue with `fj issue create --no-template --body-file <file> "Parsed size names replace the size table"`, then `fj pr create --base main --head feat/parsed-size-names --body-file <file> "feat: parsed size names"` with a `Closes #<n>` line. Merge with `fj pr merge <n> -M squash` once `ci / check` and `ci / image` pass.
