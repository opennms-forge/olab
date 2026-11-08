# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for the CLI tests."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from olab.checks import REQUIRED_PRIVILEGES
from olab.proxmox import ApiError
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


# Canned Proxmox API answers that match docs/config.example.yml.
EXAMPLE_API: dict[str, Any] = {
    "access/domains": [{"realm": "pam", "type": "pam"}, {"realm": "pve", "type": "pve"}],
    "version": {"version": "9.2.2", "release": "9.2", "repoid": "0123abcd"},
    "nodes": [{"node": "pve", "status": "online"}],
    "nodes/pve/storage": [
        {
            "storage": "local-lvm",
            "type": "lvmthin",
            "content": "images,rootdir",
            "avail": 500 * 1024**3,
            "active": 1,
        },
        {
            "storage": "local",
            "type": "dir",
            "content": "snippets,iso,vztmpl",
            "avail": 50 * 1024**3,
            "active": 1,
        },
    ],
    "nodes/pve/network": [
        {
            "iface": "vmbr0",
            "type": "bridge",
            "cidr": "192.0.2.10/24",
            "gateway": "192.0.2.1",
        },
        {"iface": "vmbr1", "type": "bridge", "bridge_vlan_aware": 1},
    ],
    "access/permissions": {
        "/": dict.fromkeys(sorted({*REQUIRED_PRIVILEGES, "VM.GuestAgent.Audit"}), 1)
    },
    "cluster/resources": [
        {"type": "qemu", "vmid": 9100, "node": "pve", "template": 1, "status": "stopped"},
        {"type": "qemu", "vmid": 7005, "node": "pve", "template": 0, "status": "running"},
    ],
    "nodes/pve/qemu/9100/config": {"name": "olab-ubuntu-26.04-20260927", "template": 1},
}


# The example host with the bridge a gateway lab's outside network names.
OUTSIDE_API: dict[str, Any] = {
    **EXAMPLE_API,
    "nodes/pve/network": [*EXAMPLE_API["nodes/pve/network"], {"iface": "vmbr2", "type": "bridge"}],
}


class FakeApi:
    """Stands in for olab.proxmox.ProxmoxApi. A response that is an ApiError is raised.

    Like Proxmox VE, it answers only access/domains to a client without a token.
    """

    def __init__(
        self, responses: dict[str, Any], token_ok: bool = True, token: str | None = None
    ) -> None:
        self.responses = responses
        self.token_ok = token_ok
        self.token = token

    def get(self, path, params=None):
        if not self.token and path != "access/domains":
            raise ApiError(401, "token rejected")
        if self.token and not self.token_ok:
            raise ApiError(401, "token rejected")
        if path not in self.responses:
            raise ApiError(404, f"404 Not Found for {path}")
        answer = self.responses[path]
        if isinstance(answer, ApiError):
            raise answer
        return answer


def is_gate_probe(argv: list[str]) -> bool:
    """The `olab up` gate's ssh probes end in `true`; the SSH waits also set ConnectTimeout."""
    return argv[0] == "ssh" and argv[-1] == "true" and "ConnectTimeout=5" not in argv


class FakeRunner:
    def __init__(
        self,
        fail_on: str | Callable[[list[str]], bool] | None = None,
        stdout: dict[str, str] | None = None,
    ):
        """`fail_on` is an argv[0], or a predicate on the argv, that makes a run fail.

        `stdout` maps argv[0] to the text returned for a capture run.
        A `virsh pool-dumpxml` call gets a dir pool at /storage unless scripted otherwise.
        """
        self.calls: list[tuple[list[str], dict | None, Path | None]] = []
        self.fail_on = fail_on
        self.stdout = stdout or {}

    def run(self, argv, env=None, cwd=None, *, quiet=False, capture=False):
        self.calls.append((list(argv), env, cwd))
        if callable(self.fail_on):
            if self.fail_on(list(argv)):
                raise RunError(argv, 3)
        elif self.fail_on and argv[0] == self.fail_on:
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

    def gate_probes(self):
        return [c for c in self.calls if is_gate_probe(c[0])]

    def after_gate(self):
        """The calls without the gate's ssh probes."""
        return [c for c in self.calls if not is_gate_probe(c[0])]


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
    lab["api"](OUTSIDE_API)
    spec = gateway_spec_file(lab["tmp"], outside)
    r = runner_cls(stdout={"tofu": json.dumps({"gw": {"ens19": ["203.0.113.77"]}})})
    return spec, r
