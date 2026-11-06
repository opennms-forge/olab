# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for the CLI tests."""

import json
from pathlib import Path

import yaml

from olab.run import RunError

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "core-single.yml"
EXAMPLE = ROOT / "docs" / "config.example.yml"
TOKEN = "olab-test-token-9f3a1c"


POOL_XML = """<pool type='dir'>
  <name>default</name>
  <uuid>6f1c2a3e-0d4b-4c58-9a57-1f0e5b7d9c11</uuid>
  <capacity unit='bytes'>1000204886016</capacity>
  <allocation unit='bytes'>52428800</allocation>
  <available unit='bytes'>999000000000</available>
  <source>
  </source>
  <target>
    <path>/storage</path>
    <permissions>
      <mode>0711</mode>
      <owner>0</owner>
      <group>0</group>
    </permissions>
  </target>
</pool>
"""


class FakeRunner:
    def __init__(self, fail_on: str | None = None, stdout: dict[str, str] | None = None):
        """`stdout` maps argv[0] to the text returned for a capture run.

        A `virsh pool-dumpxml` call gets a dir pool at /storage unless scripted otherwise.
        """
        self.calls: list[tuple[list[str], dict | None, Path | None]] = []
        self.fail_on = fail_on
        self.stdout = stdout or {}

    def run(self, argv, env=None, cwd=None, *, quiet=False, capture=False):
        self.calls.append((list(argv), env, cwd))
        if self.fail_on and argv[0] == self.fail_on:
            raise RunError(argv, 3)
        if not capture:
            return None
        if argv[0] in self.stdout:
            return self.stdout[argv[0]]
        return POOL_XML if "pool-dumpxml" in argv else ""

    def argv0s(self):
        return [a[0] for a, _, _ in self.non_ssh()]

    def non_ssh(self):
        return [c for c in self.calls if c[0][0] not in ("ssh", "ssh-keygen")]


def write_modified(tmp_path, mutate) -> Path:
    """Write the core-single fixture with `mutate(data)` applied and return its path."""
    data = yaml.safe_load(FIXTURE.read_text())
    mutate(data)
    path = tmp_path / "spec.yml"
    path.write_text(yaml.safe_dump(data))
    return path


def _spec(tmp_path, **changes):
    data = yaml.safe_load(FIXTURE.read_text())
    data.update(changes)
    path = tmp_path / "spec" / "lab.yml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(data))
    return path


def gateway_spec_file(tmp_path, outside=None, base=FIXTURE, name="lab") -> Path:
    """Write `base` renamed to `name` with a gateway component `gw` and return its path."""
    data = yaml.safe_load(base.read_text())
    data["name"] = name
    data["components"]["gw"] = {
        "kind": "gateway",
        "version": "1",
        "size": "c1-m1",
        "outside": outside or {"address": "dhcp"},
    }
    path = tmp_path / "gateway" / f"{name}.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data))
    return path


def _gateway_up(lab, outside=None, runner_cls=FakeRunner):
    """A gateway lab on Proxmox with an outside network; tofu reports 203.0.113.77 on ens19."""
    lab["cfg"]["providers"]["proxmox"]["outside"] = {"bridge": "vmbr2", "vlan": 20}
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    spec = gateway_spec_file(lab["tmp"], outside)
    r = runner_cls(stdout={"tofu": json.dumps({"gw": {"ens19": ["203.0.113.77"]}})})
    return spec, r
