# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "compose-check.py"
# In the order the script checks them: by file name.
SPECS = [p.stem for p in sorted((ROOT / "catalog").glob("*.yml")) if not p.stem.startswith("vm-")]
# The smallest and the largest stack of the editor, checked after the catalog.
BUNDLES = ["bundle-small", "bundle-full"]


def run(tmp_path, exit_code=0, catalog=ROOT / "catalog"):
    """Run the script on `catalog` with a fake docker that logs its arguments and exits with
    `exit_code`.

    The script comes in on stdin, as `make compose-check` feeds it to the image.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    docker = bin_dir / "docker"
    docker.write_text(f'#!/bin/sh\necho "$*" >> {log}\nexit {exit_code}\n')
    docker.chmod(0o755)
    out = tmp_path / "compose"
    r = subprocess.run(
        [sys.executable, "-", str(catalog), str(out)],
        stdin=SCRIPT.open(),
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        check=False,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return r, out, calls


def test_renders_and_validates_every_catalog_spec_compose_runs(tmp_path):
    assert len(SPECS) >= 3
    r, out, calls = run(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.name for p in out.iterdir()) == sorted(SPECS + BUNDLES)
    for name in SPECS:
        doc = yaml.safe_load((out / name / "compose.yml").read_text())
        assert doc["name"] == f"olab-{name}"
        assert "POSTGRES_PASSWORD=" in (out / name / ".env").read_text()
    assert calls == [f"compose --project-directory {out / n} config -q" for n in SPECS + BUNDLES]


def test_bundles_are_what_the_editor_downloads(tmp_path):
    _, out, _ = run(tmp_path)
    small, full = (yaml.safe_load((out / n / "compose.yml").read_text()) for n in BUNDLES)
    assert set(small["services"]) == {"core-init", "core", "postgresql"}
    assert {"mimir", "minion", "sentinel", "kafka", "elasticsearch"} <= set(full["services"])
    assert {"nl6", "grafana", "prometheus", "pyroscope", "kafbat", "pgadmin"} <= set(
        full["services"]
    )
    assert (out / "bundle-full" / "core" / "init.sh").is_file()


def test_fails_when_compose_rejects_a_project(tmp_path):
    r, _, calls = run(tmp_path, exit_code=1)
    assert r.returncode == 1
    assert len(calls) == len(SPECS + BUNDLES), "every project is checked, not only the first"
    assert all(n in r.stderr for n in SPECS + BUNDLES)


def test_fails_on_a_spec_olab_up_refuses(tmp_path):
    catalog = tmp_path / "catalog"
    catalog.mkdir()
    for name in SPECS:
        data = yaml.safe_load((ROOT / "catalog" / f"{name}.yml").read_text())
        if name == "core":
            data["post_deploy"] = ["extra.yml"]
        (catalog / f"{name}.yml").write_text(yaml.safe_dump(data))
    r, _, calls = run(tmp_path, catalog=catalog)
    assert r.returncode == 1
    assert "core: post_deploy[0]:" in r.stderr
    assert len(calls) == len(SPECS + BUNDLES) - 1, "the other projects are still checked"


def test_ci_image_job_runs_the_target():
    makefile = (ROOT / "Makefile").read_text().split("\ninclude ", 1)[1]
    recipe = re.search(r"^compose-check:.*\n((?:\t.*\n)+)", makefile, re.M)[1]
    # A job container that drives the host's Docker cannot bind-mount its own checkout.
    assert " -v " not in recipe and "/opt/olab/catalog" in recipe
    ci = yaml.safe_load((ROOT / ".forgejo" / "workflows" / "ci.yml").read_text())
    steps = [s.get("run") for s in ci["jobs"]["image-smoke"]["steps"]]
    assert steps.index("make compose-check") > steps.index("make image-smoke")
