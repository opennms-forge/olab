# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
from ipaddress import IPv4Network

import pytest

from olab.engine import engine_gate, engine_subnets
from tests.helpers import GLIBC_ERROR, FakeRunner, fake_engine


def _engine(compose="5.5.0", mem="17179869184", api="1.51"):
    return FakeRunner(stdout={"docker": fake_engine(api, compose, int(mem))})


def test_all_pass():
    results = engine_gate(_engine(), None, 12288)
    assert [(r.key, r.status) for r in results] == [
        ("providers.compose.engine", "pass"),
        ("providers.compose.compose", "pass"),
        ("providers.compose.memory", "pass"),
    ]


def test_engine_down():
    results = engine_gate(FakeRunner(fail_on="docker"), None, 12288)
    assert [(r.key, r.status) for r in results] == [("providers.compose.engine", "fail")]
    assert "Docker Desktop" in results[0].message
    assert "systemctl start docker" in results[0].message


def test_compose_too_old():
    results = engine_gate(_engine(compose="2.20.3"), None, 0)
    assert results[-1].key == "providers.compose.compose"
    assert results[-1].status == "fail"
    assert "2.23.1" in results[-1].message


@pytest.mark.parametrize("version", ["v5.5.0", "5.5.0", "2.23.1", "v2.40.0\n"])
def test_compose_ok(version):
    results = engine_gate(_engine(compose=version), None, 0)
    assert results[-1].key == "providers.compose.compose"
    assert results[-1].status == "pass"


def test_memory_short():
    results = engine_gate(_engine(mem="8589934592"), None, 12288)
    assert results[-1].key == "providers.compose.memory"
    assert results[-1].status == "fail"
    for text in ("12288 MiB", "8192 MiB", "Docker Desktop"):
        assert text in results[-1].message


@pytest.mark.parametrize(("lab_mib", "status"), [(16384, "pass"), (16385, "fail")])
def test_memory_exactly_the_lab_passes(lab_mib, status):
    """The gate asks that the engine has the lab's memory, so an exact fit passes."""
    results = engine_gate(_engine(mem=str(16384 * 1024 * 1024)), None, lab_mib)
    assert (results[-1].key, results[-1].status) == ("providers.compose.memory", status)


def test_memory_zero_lab_skips():
    runner = _engine(mem="1")
    results = engine_gate(runner, None, 0)
    assert all(r.status == "pass" for r in results)
    assert not any("MemTotal" in a for argv, _, _ in runner.calls for a in argv)


def test_stops_at_first_fail():
    results = engine_gate(_engine(compose="2.0.0", mem="1"), None, 12288)
    assert [r.key for r in results] == ["providers.compose.engine", "providers.compose.compose"]


def test_engine_api_too_old():
    results = engine_gate(_engine(api="1.43"), None, 0)
    assert [(r.key, r.status) for r in results] == [("providers.compose.engine", "fail")]
    assert "1.43" in results[0].message and "1.44" in results[0].message


@pytest.mark.parametrize("api", ["1.44", "1.51\n"])
def test_engine_api_ok(api):
    results = engine_gate(_engine(api=api), None, 0)
    assert results[0].key == "providers.compose.engine"
    assert results[0].status == "pass"


def test_engine_subnets():
    runner = FakeRunner(
        stdout={
            "docker": fake_engine(
                networks={
                    "bridge": ["198.51.100.0/24"],
                    "spike_db": ["198.18.0.0/24", "fd00:42::/64"],
                    "host": [],
                }
            )
        }
    )
    assert engine_subnets(runner, None) == {
        IPv4Network("198.51.100.0/24"),
        IPv4Network("198.18.0.0/24"),
    }


def test_engine_subnets_without_networks():
    runner = FakeRunner(stdout={"docker": fake_engine()})
    assert engine_subnets(runner, None) == set()
    assert not any("inspect" in argv for argv, _, _ in runner.calls)


def test_compose_plugin_missing():
    """`docker compose version` fails when the engine's CLI has no Compose plugin."""
    runner = FakeRunner(
        fail_on=lambda a: a[:2] == ["docker", "compose"], stdout={"docker": fake_engine()}
    )
    results = engine_gate(runner, None, 0)
    assert (results[-1].key, results[-1].status) == ("providers.compose.compose", "fail")
    assert "found no answer" in results[-1].message


@pytest.mark.parametrize(
    "runner",
    [
        FakeRunner(fail_on=lambda a: "info" in a, stdout={"docker": fake_engine()}),
        FakeRunner(stdout={"docker": lambda a: "n/a" if "info" in a else fake_engine()(a)}),
    ],
    ids=["info fails", "info not a number"],
)
def test_memory_unknown(runner):
    results = engine_gate(runner, None, 12288)
    assert (results[-1].key, results[-1].status) == ("providers.compose.memory", "fail")
    assert "12288 MiB" in results[-1].message
    assert "0 MiB" not in results[-1].message
    assert "does not report" in results[-1].message


def test_engine_subnets_without_ipam_config():
    """A real engine gives `host` and `none` a null Config, and may give no IPAM at all."""
    inspect = [
        {"Name": "bridge", "IPAM": {"Config": [{"Subnet": "198.51.100.0/24"}]}},
        {"Name": "host", "IPAM": {"Config": None}},
        {"Name": "none", "IPAM": None},
    ]

    def respond(argv):
        if argv[1:3] == ["network", "ls"]:
            return "bridge\nhost\nnone\n"
        return json.dumps(inspect)

    runner = FakeRunner(stdout={"docker": respond})
    assert engine_subnets(runner, None) == {IPv4Network("198.51.100.0/24")}


IMAGE = "opennms/horizon:36.0.6"


def _cpu(arch="x86_64", run_error=GLIBC_ERROR, mem=16 * 1024**3):
    return FakeRunner(stdout={"docker": fake_engine(mem=mem, arch=arch, run_error=run_error)})


def _runs(r):
    return [argv for argv, _, _ in r.calls if argv[:2] == ["docker", "run"]]


def test_cpu_probe_refuses_without_avx2():
    results = engine_gate(_cpu(), None, 12288, IMAGE)
    assert (results[-1].key, results[-1].status) == ("providers.compose.cpu", "fail")
    for text in ("AVX2 (x86-64-v3)", IMAGE, "host on Proxmox", "native amd64 or arm64"):
        assert text in results[-1].message


def test_cpu_probe_passes_with_avx2():
    r = _cpu(run_error="")
    results = engine_gate(r, None, 12288, IMAGE)
    assert (results[-1].key, results[-1].status) == ("providers.compose.cpu", "pass")
    assert IMAGE in results[-1].message
    assert _runs(r) == [["docker", "run", "--rm", "--entrypoint", "/bin/true", IMAGE]]


@pytest.mark.parametrize("arch", ["aarch64", ""])
def test_cpu_probe_skipped_off_x86_64(arch):
    """arm64 images have no CPU floor, and an engine that names no architecture is not probed."""
    r = _cpu(arch=arch)
    assert engine_gate(r, None, 12288, IMAGE)[-1].key == "providers.compose.memory"
    assert _runs(r) == []


def test_cpu_probe_skipped_without_image():
    r = _cpu()
    assert engine_gate(r, None, 12288)[-1].key == "providers.compose.memory"
    assert _runs(r) == []


def test_cpu_probe_skipped_after_memory_fail():
    r = _cpu(mem=1)
    results = engine_gate(r, None, 12288, IMAGE)
    assert (results[-1].key, results[-1].status) == ("providers.compose.memory", "fail")
    assert _runs(r) == []


def test_cpu_probe_other_failure():
    """A probe that fails for another reason, such as a pull error, names image and error."""
    # The Docker CLI ends a daemon error with a hint to its own help.
    r = _cpu(
        run_error="Unable to find image locally\n"
        "docker: Error response from daemon: manifest unknown\n\n"
        "Run 'docker run --help' for more information"
    )
    results = engine_gate(r, None, 12288, IMAGE)
    assert (results[-1].key, results[-1].status) == ("providers.compose.cpu", "fail")
    assert IMAGE in results[-1].message
    assert "manifest unknown" in results[-1].message
    assert "--help" not in results[-1].message
    assert "AVX2" not in results[-1].message


def test_cpu_probe_says_it_may_pull(capsys):
    """The probe can pull a large image, so the user learns why the gate takes a while."""
    engine_gate(_cpu(run_error=""), None, 12288, IMAGE)
    err = capsys.readouterr().err
    assert IMAGE in err
    assert "pull" in err
