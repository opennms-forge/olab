#!/usr/bin/env python3
# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Validate the projects olab writes with Compose: the catalog's labs and the editor's stacks.

Usage: compose-check.py CATALOG OUT
Renders every spec of CATALOG that runs on Compose, skipping the vm-* specs, which run on VMs
only, and refuses each spec `olab up` would refuse.
Writes every other lab to OUT/<name>/ (compose.yml and .env), and unpacks the smallest and
the largest stack of the editor to OUT/bundle-small/ and OUT/bundle-full/. Then runs
`docker compose config -q` in each.
Writes no olab state: the allocation lives in a temporary directory and the secrets
are fixed placeholders.
Exits 1 when any spec is refused or Compose rejects its project, after checking all of them.
The script reads nothing next to itself, so it also runs from stdin (`python - ...`).
"""

import io
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from olab.allocate import allocate_compose
from olab.compose import check_spec, write_project
from olab.config import load_config
from olab.editor import archive
from olab.secrets import KEYS
from olab.spec import SpecError, load_spec

BUNDLES = {
    "bundle-small": {"store": "rrd"},
    "bundle-full": {
        "store": "mimir",
        "components": [
            "minion",
            "sentinel",
            "nl6",
            "grafana",
            "prometheus",
            "pyroscope",
            "kafbat",
            "pgadmin",
        ],
    },
}


def accepts(project: Path) -> bool:
    """Whether Compose accepts the project in this directory."""
    argv = ["docker", "compose", "--project-directory", str(project), "config", "-q"]
    return subprocess.run(argv, check=False).returncode == 0


def main(catalog: Path, out: Path) -> int:
    secrets = {key: f"compose-check-{key}" for key in KEYS}
    failed, projects = [], []
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp)
        # Through the loader, so the provider gets the defaults a `compose: {}` config gets.
        (state / "config.yml").write_text("providers:\n  compose: {}\n")
        provider = load_config(state / "config.yml").provider("compose")
        for path in sorted(catalog.glob("*.yml")):
            if path.stem.startswith("vm-"):
                continue
            spec = load_spec(path)
            try:
                check_spec(spec)
            except SpecError as e:
                failed.append(f"{spec.name}: {e}")
                continue
            project = out / spec.name
            write_project(spec, allocate_compose(spec, provider, state), secrets, project)
            projects.append(project)
    for name, choices in BUNDLES.items():
        stack = io.BytesIO(archive({"provider": "compose", "name": name, **choices}))
        # olab built this archive a moment ago, and the data filter refuses paths outside out.
        # nosemgrep: trailofbits.python.tarfile-extractall-traversal.tarfile-extractall-traversal
        with tarfile.open(fileobj=stack, mode="r:gz") as tar:
            tar.extractall(out, filter="data")
        projects.append(out / name)
    for project in projects:
        if accepts(project):
            print(f"compose-check: {project.name} ok")
        else:
            failed.append(f"Compose rejects {project}/compose.yml")
    for message in failed:
        print(f"compose-check: {message}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
