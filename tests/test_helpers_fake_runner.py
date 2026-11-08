# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import pytest

from olab.run import RunError
from tests.helpers import FakeRunner, kvm_host


def test_fake_runner_callable_stdout_and_ssh_commands():
    r = FakeRunner(stdout={"ssh": kvm_host()})
    out = r.run(
        [
            "ssh",
            "-i",
            "k",
            "root@kvm.example.net",
            "virsh --connect qemu:///system pool-list --all --name",
        ],
        capture=True,
    )
    assert out == "default\n"
    assert r.ssh_commands() == ["virsh --connect qemu:///system pool-list --all --name"]


def test_kvm_host_override_raises():
    r = FakeRunner(stdout={"ssh": kvm_host({"pool-info": RunError})})
    with pytest.raises(RunError):
        r.run(
            ["ssh", "root@kvm.example.net", "virsh --connect qemu:///system pool-info default"],
            capture=True,
        )


def test_kvm_host_rejects_an_unknown_override_key():
    with pytest.raises(AssertionError):
        kvm_host({"pool-lst": "default\n"})


def test_kvm_host_active_lists_match_before_the_all_lists():
    r = FakeRunner(stdout={"ssh": kvm_host({"net-list --name": "", "pool-list --name": ""})})
    virsh = "virsh --connect qemu:///system"
    ask = lambda c: r.run(["ssh", "root@kvm.example.net", f"{virsh} {c}"], capture=True)  # noqa: E731
    assert ask("net-list --name") == ""
    assert ask("net-list --all --name") == "default\nolab-mgmt\n"
    assert ask("pool-list --name") == ""
    assert ask("pool-list --all --name") == "default\n"
