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
from olab.vsphere_host import REQUIRED_PRIVILEGES as VSPHERE_PRIVILEGES
from olab.vsphere_host import VsphereError

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "core-single.yml"
COMPOSE_FIXTURE = ROOT / "tests" / "fixtures" / "compose-core-single.yml"
EXAMPLE = ROOT / "tests" / "fixtures" / "config.example.yml"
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


# Canned Proxmox API answers that match tests/fixtures/config.example.yml.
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


# The example KVM host's dir pool, at the libvirt default path.
KVM_POOL_XML = POOL_XML.replace("/storage", "/var/lib/libvirt/images")

# Canned answers of the example KVM host, by a substring of the remote command.
# The order matters: the first key the command contains wins.
KVM_HOST: dict[str, str] = {
    "version": (
        "Compiled against library: libvirt 11.0.0\n"
        "Using library: libvirt 11.0.0\n"
        "Using API: QEMU 11.0.0\n"
        "Running hypervisor: QEMU 9.2.0\n"
    ),
    # Active pools only; it precedes the `--all` listing, which it is not a substring of.
    "pool-list --name": "default\n",
    "pool-list": "default\n",
    "pool-dumpxml": KVM_POOL_XML,
    "pool-info": (
        "Name:           default\n"
        "State:          running\n"
        "Persistent:     yes\n"
        "Autostart:      yes\n"
        "Capacity:       931.32 GiB\n"
        "Allocation:     31.32 GiB\n"
        "Available:      900.00 GiB\n"
    ),
    # Active networks only, matched before the `--all` listing.
    "net-list --name": "default\nolab-mgmt\n",
    "net-list": "default\nolab-mgmt\n",
    "net-dumpxml": (
        "<network><name>olab-mgmt</name>"
        "<ip address='198.51.100.1' netmask='255.255.255.0'/></network>"
    ),
    "vol-list": (
        " Name                               Path\n"
        "-----------------------------------------------------------------------------\n"
        " olab-ubuntu-26.04-20260927.qcow2   "
        "/var/lib/libvirt/images/olab-ubuntu-26.04-20260927.qcow2\n"
    ),
    "link show": '[{"ifname":"br0"},{"ifname":"virbr0"}]',
    "addr show": json.dumps(
        [
            {
                "ifname": "br0",
                "addr_info": [{"family": "inet", "local": "198.51.100.10", "prefixlen": 24}],
            }
        ]
    ),
    "route show": '[{"dst":"default","gateway":"198.51.100.1","dev":"br0"}]',
    "/dev/kvm": "",
    "test -d": "",
    "true": "",
}

# ssh options that take a value, so the host is not mistaken for one.
_SSH_VALUE_OPTIONS = frozenset({"-i", "-p", "-o", "-l", "-F", "-J", "-W"})


def remote_command(argv: list[str]) -> str:
    """Return the remote command of an ssh argv: the arguments after the host, joined."""
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in _SSH_VALUE_OPTIONS else 1
    return " ".join(argv[i + 1 :])


def kvm_host(overrides: dict[str, Any] | None = None) -> Callable[[list[str]], str]:
    """Return a responder for `FakeRunner.stdout["ssh"]` that plays the example KVM host.

    `overrides` replaces an answer by its KVM_HOST key; the value RunError makes it fail.
    """
    overrides = overrides or {}
    assert overrides.keys() <= KVM_HOST.keys(), (
        f"unknown KVM_HOST keys {overrides.keys() - KVM_HOST.keys()}"
    )
    answers = {**KVM_HOST, **overrides}

    def respond(argv: list[str]) -> str:
        command = remote_command(argv)
        for match in KVM_HOST:
            if match in command:
                answer = answers[match]
                if answer is RunError:
                    raise RunError(argv, 1)
                return answer
        return ""

    return respond


# How the remote commands of the KVM gate start; the Proxmox gate only runs `true`.
_GATE_COMMANDS = ("virsh --connect qemu:///system", "test -e", "test -d")


def is_gate_probe(argv: list[str]) -> bool:
    """The `olab up` gate's ssh probes run `true`, virsh, `test -e` or `test -d`.

    The SSH waits also set ConnectTimeout.
    """
    if argv[0] != "ssh" or "ConnectTimeout=5" in argv:
        return False
    command = remote_command(argv)
    return command == "true" or command.startswith(_GATE_COMMANDS)


class FakeRunner:
    def __init__(
        self,
        fail_on: str | Callable[[list[str]], bool] | None = None,
        stdout: dict[str, str | Callable[[list[str]], str]] | None = None,
    ):
        """`fail_on` is an argv[0], or a predicate on the argv, that makes a run fail.

        `stdout` maps argv[0] to the text returned for a capture run, or to a callable
        that gets the argv and returns that text.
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
            answer = self.stdout[argv[0]]
            return answer(list(argv)) if callable(answer) else answer
        return POOL_XML if "pool-dumpxml" in argv else ""

    def ssh_commands(self) -> list[str]:
        """The remote command of every ssh call, in order."""
        return [remote_command(a) for a, _, _ in self.calls if a[0] == "ssh"]

    def argv0s(self):
        return [a[0] for a, _, _ in self.non_ssh()]

    def non_ssh(self):
        return [c for c in self.calls if c[0][0] not in ("ssh", "ssh-keygen")]

    def gate_probes(self):
        return [c for c in self.calls if is_gate_probe(c[0])]

    def after_gate(self):
        """The calls without the gate's ssh probes."""
        return [c for c in self.calls if not is_gate_probe(c[0])]


def compose_lab(lab) -> None:
    """Replace the lab's config with one that has only the compose provider."""
    lab["cfg_path"].write_text(yaml.safe_dump({"providers": {"compose": {}}}))


def compose_beside_proxmox(lab) -> None:
    """Add the compose provider to the lab's config, which keeps its proxmox provider."""
    cfg = {**lab["cfg"], "providers": {**lab["cfg"]["providers"], "compose": {}}}
    lab["cfg_path"].write_text(yaml.safe_dump(cfg))


def compose_envs(r: FakeRunner) -> list[dict | None]:
    """The environment of every `docker compose` call that `compose_calls` lists."""
    return [env for a, env, _ in r.calls if a in compose_calls(r)]


# What glibc prints when a UBI 10 image starts on a CPU below x86-64-v3.
GLIBC_ERROR = "Fatal glibc error: CPU does not support x86-64-v3"


def fake_engine(
    api: str = "1.51",
    compose: str = "5.5.0",
    mem: int = 16 * 1024**3,
    networks: dict[str, list[str]] | None = None,
    arch: str = "x86_64",
    run_error: str = "",
) -> Callable[[list[str]], str]:
    """Return a responder for `FakeRunner.stdout["docker"]` that plays a container engine.

    It answers the engine API version, the Compose version, the memory in bytes, its
    architecture and its networks, given as name to subnets. A `docker run` fails with
    `run_error` as its stderr when that is set, and succeeds otherwise.
    """
    networks = networks or {}

    def respond(argv: list[str]) -> str:
        if argv[1] == "run" and run_error:
            raise RunError(argv, 127, output=run_error)
        if argv[1] == "version":
            return api
        if argv[1:3] == ["network", "ls"]:
            return "".join(f"{name}\n" for name in networks)
        if argv[1:3] == ["network", "inspect"]:
            return json.dumps(
                [
                    {"Name": n, "IPAM": {"Config": [{"Subnet": s} for s in networks[n]]}}
                    for n in argv[3:]
                ]
            )
        if argv[1] == "compose":
            return compose
        if "{{.MemTotal}}" in argv:
            return str(mem)
        if "{{.Architecture}}" in argv:
            return arch
        return ""

    return respond


def engine_runner(
    compose_fails: str | None = None, networks: dict[str, list[str]] | None = None
) -> FakeRunner:
    """A FakeRunner playing a container engine with API 1.51, Compose 5.5.0 and 16 GiB.

    `compose_fails` names a `docker compose` subcommand (up, down) that exits non-zero.
    `networks` are the engine's networks, as for `fake_engine`.
    """
    return FakeRunner(
        fail_on=lambda a: a[:2] == ["docker", "compose"] and compose_fails in a,
        stdout={"docker": fake_engine(networks=networks)},
    )


def compose_calls(r: FakeRunner) -> list[list[str]]:
    """The argv of every `docker compose` call but the gate's version probe."""
    return [a for a, _, _ in r.calls if a[:2] == ["docker", "compose"] and "version" not in a]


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
        "resources": {"cpu": 1, "memory": "1Gi"},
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


# The vCenter inventory that matches tests/fixtures/config.example.yml.
EXAMPLE_INVENTORY: dict[str, Any] = {
    "dc1": {
        "clusters": {"cluster1": {"hosts": ["esx1.example.net"], "drs": True}},
        "datastores": {"datastore1": 900},
        "switches": ["DSwitch-Lab"],
        "portgroups": ["PG-LAB-MGMT", "PG-LAB-OUT", "VM Network"],
        "folders": ["olab"],
        "templates": {"olab-ubuntu-26.04-20260927": "template"},
    }
}


class FakeInventory:
    """Stands in for olab.vsphere_host.PyvmomiInventory, answering from a dict.

    `privileges` defaults to the required set; `login=False` makes the fake_vsphere
    factory reject the login.
    """

    def __init__(
        self, data: dict[str, Any], privileges: frozenset[str] | None = None, login: bool = True
    ) -> None:
        self.data = data
        self._privileges = VSPHERE_PRIVILEGES if privileges is None else privileges
        self.login = login
        self.closed = False

    def _dc(self, dc: str) -> dict[str, Any]:
        if dc not in self.data:
            raise VsphereError(f"datacenter {dc} not found")
        return self.data[dc]

    def _cluster(self, dc: str, cluster: str) -> dict[str, Any]:
        clusters = self._dc(dc)["clusters"]
        if cluster not in clusters:
            raise VsphereError(f"cluster {cluster} not found")
        return clusters[cluster]

    def datacenters(self) -> list[str]:
        return list(self.data)

    def clusters(self, dc: str) -> list[str]:
        return list(self._dc(dc)["clusters"])

    def datastores(self, dc: str) -> list[tuple[str, int]]:
        return list(self._dc(dc)["datastores"].items())

    def switches(self, dc: str) -> list[str]:
        return list(self._dc(dc)["switches"])

    def portgroups(self, dc: str) -> list[str]:
        return list(self._dc(dc)["portgroups"])

    def folders(self, dc: str) -> list[str]:
        return list(self._dc(dc)["folders"])

    def hosts(self, dc: str, cluster: str) -> list[str]:
        return list(self._cluster(dc, cluster)["hosts"])

    def drs_enabled(self, dc: str, cluster: str) -> bool:
        return bool(self._cluster(dc, cluster)["drs"])

    def host_memory_mib(self, dc: str, cluster: str, host: str) -> int:
        # A host big enough for any test lab, unless the cluster data names a size.
        return self._cluster(dc, cluster).get("host_memory_mib", {}).get(host, 262144)

    def template(self, dc: str, name: str) -> str | None:
        return self._dc(dc)["templates"].get(name)

    def privileges(self, cluster: tuple[str, str] | None = None) -> frozenset[str]:
        # vCenter reports a privilege on an entity when it is granted there or propagates
        # from above, so a cluster reports its own grants plus the session's root grants.
        if cluster is not None:
            return self._privileges | frozenset(self._cluster(*cluster).get("privileges", ()))
        return self._privileges

    def close(self) -> None:
        self.closed = True
