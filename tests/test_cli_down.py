# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json

import yaml

from olab import cli
from olab.run import RunError
from tests.helpers import (
    COMPOSE_FIXTURE,
    FIXTURE,
    TOKEN,
    FakeRunner,
    _gateway_up,
    _spec,
    compose_beside_proxmox,
    compose_calls,
    compose_envs,
    compose_lab,
    engine_runner,
    kvm_host,
)


def _dep(lab, name="core-single"):
    return lab["state"] / "deployments" / name


def _fake_state(lab, name="core-single"):
    (_dep(lab, name) / "tofu").mkdir(exist_ok=True)
    (_dep(lab, name) / "tofu" / "terraform.tfstate").write_text('{"resources": [1]}')


def test_down_destroys_and_frees(lab):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    _fake_state(lab)
    r = FakeRunner()
    assert cli.main(["down", "core-single"], runner=r) == 0
    assert r.argv0s() == ["tofu", "tofu"]
    init, destroy = (a for a, _, _ in r.non_ssh())
    assert "init" in init and "destroy" in destroy
    assert "-auto-approve" in destroy and "-input=false" in destroy
    assert not _dep(lab).exists()
    other = _spec(lab["tmp"], name="other-lab")
    assert cli.main(["up", "-f", str(other)], runner=FakeRunner()) == 0
    alloc = json.loads((_dep(lab, "other-lab") / "allocation.json").read_text())
    assert "192.0.2.100" in [n["mgmt"] for n in alloc["nodes"]]


def test_down_env_has_token_only_for_tofu(lab):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    _fake_state(lab)
    (_dep(lab) / "tofu" / ".terraform").mkdir()
    r = FakeRunner()
    assert cli.main(["down", "core-single"], runner=r) == 0
    assert r.argv0s() == ["tofu"]
    for _argv, env, _ in r.calls:
        assert env is not None and "PROXMOX_VE_API_TOKEN" not in env
        assert env["TF_VAR_proxmox_api_token"] == TOKEN


def test_down_after_failed_up(lab):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner(fail_on="tofu")) == 1
    assert _dep(lab).exists()
    r = FakeRunner()
    assert cli.main(["down", "core-single"], runner=r) == 0
    assert not _dep(lab).exists()
    assert "destroy" not in [a for argv, _, _ in r.calls for a in argv]


def test_down_forgets_host_keys(lab):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    known = lab["state"] / "known_hosts"
    known.write_text("")
    r = FakeRunner()
    assert cli.main(["down", "core-single"], runner=r) == 0
    assert [a for a, _, _ in r.calls if a[0] == "ssh-keygen"] == [
        ["ssh-keygen", "-R", addr, "-f", str(known)]
        for addr in ("192.0.2.100", "192.0.2.101", "192.0.2.102")
    ]


def test_down_forgets_outside_host_key(lab):
    # up drops the gateway's outside key, so down must too (#187).
    spec, r = _gateway_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    known = lab["state"] / "known_hosts"
    known.write_text("")
    r = FakeRunner()
    assert cli.main(["down", "lab"], runner=r) == 0
    removed = [a[2] for a, _, _ in r.calls if a[0] == "ssh-keygen"]
    assert "203.0.113.77" in removed
    assert len(removed) == len(set(removed))


class _FailFullApply(FakeRunner):
    """Applies the gateway, then fails the apply of the rest of the lab."""

    def run(self, argv, env=None, cwd=None, *, quiet=False, capture=False):
        if (
            argv[0] == "tofu"
            and "apply" in argv
            and not any(a.startswith("-target=") for a in argv)
        ):
            self.calls.append((list(argv), env, cwd))
            raise RunError(argv, 1)
        return super().run(argv, env, cwd, quiet=quiet, capture=capture)


def test_down_forgets_outside_key_after_failed_up(lab):
    # The gateway's key is added before the endpoints are written, so a failed up
    # must still leave down the outside address (#187).
    spec, _ = _gateway_up(lab)
    _, r = _gateway_up(lab, runner_cls=_FailFullApply)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 1
    assert not (_dep(lab, "lab") / "endpoints.json").exists()
    (lab["state"] / "known_hosts").write_text("")
    r = FakeRunner()
    assert cli.main(["down", "lab"], runner=r) == 0
    assert "203.0.113.77" in [a[2] for a, _, _ in r.calls if a[0] == "ssh-keygen"]


def test_down_destroy_failure_keeps_dir(lab, capsys):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    _fake_state(lab)
    assert cli.main(["down", "core-single"], runner=FakeRunner(fail_on="tofu")) == 1
    assert (_dep(lab) / "allocation.json").is_file()
    assert "olab down core-single" in capsys.readouterr().err


def test_down_unreadable_allocation_still_removes(lab, capsys):
    d = _dep(lab)
    d.mkdir(parents=True)
    (d / "allocation.json").write_text("{nope")
    assert cli.main(["down", "core-single"], runner=FakeRunner()) == 0
    assert not d.exists()
    assert "unreadable" in capsys.readouterr().err


def test_down_unknown_name(lab, capsys):
    r = FakeRunner()
    assert cli.main(["down", "nope"], runner=r) == 2
    assert r.calls == []
    assert "no deployment nope" in capsys.readouterr().err


def test_down_missing_token_exit_2(lab, monkeypatch, capsys):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    _fake_state(lab)
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN")
    r = FakeRunner()
    assert cli.main(["down", "core-single"], runner=r) == 2
    assert r.calls == [] and _dep(lab).exists()
    assert "PROXMOX_VE_API_TOKEN" in capsys.readouterr().err


def test_down_without_state_needs_no_token(lab, monkeypatch):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN")
    assert cli.main(["down", "core-single"], runner=FakeRunner()) == 0
    assert not _dep(lab).exists()


def test_down_zero_byte_state_skips_tofu(lab, monkeypatch):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    (_dep(lab) / "tofu").mkdir(exist_ok=True)
    (_dep(lab) / "tofu" / "terraform.tfstate").write_text("")
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN")
    r = FakeRunner()
    assert cli.main(["down", "core-single"], runner=r) == 0
    assert r.argv0s() == [] and not _dep(lab).exists()


def test_show_lists(lab, capsys):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    other = _spec(lab["tmp"], name="other-lab")
    kvm = FakeRunner(stdout={"ssh": kvm_host()})
    assert cli.main(["up", "-f", str(other), "--provider", "kvm"], runner=kvm) == 0
    bad = _dep(lab, "broken")
    bad.mkdir()
    (bad / "allocation.json").write_text("{nope")
    capsys.readouterr()
    assert cli.main(["show"], runner=FakeRunner()) == 0
    out = capsys.readouterr().out
    assert "core-single" in out and "proxmox" in out and "192.0.2.100" in out
    assert "other-lab" in out and "kvm" in out
    assert "broken (unreadable)" in out


def test_show_name_prints_summary(lab, capsys):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    capsys.readouterr()
    assert cli.main(["show", "core-single"]) == 0
    out = capsys.readouterr().out
    assert "core-single is up on proxmox" in out and "8443" in out
    assert cli.main(["show", "nope"]) == 2


def test_show_prints_placement(lab, capsys):
    lab["cfg"]["providers"]["proxmox"]["numa"] = [
        {"cpus": "0-3", "memory_gib": 32},
        {"cpus": "4-7", "memory_gib": 32},
    ]
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    capsys.readouterr()
    assert cli.main(["show", "core-single"]) == 0
    assert "numa node 1  cpus 4-7" in capsys.readouterr().out


def test_endpoints_formats(lab, capsys):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    capsys.readouterr()
    assert cli.main(["endpoints", "core-single"]) == 0
    assert json.loads(capsys.readouterr().out)["deployment"] == "core-single"
    assert cli.main(["endpoints", "core-single", "--format", "yaml"]) == 0
    assert yaml.safe_load(capsys.readouterr().out)["deployment"] == "core-single"


def test_endpoints_missing_hints_up(lab, capsys):
    _dep(lab).mkdir(parents=True)
    assert cli.main(["endpoints", "core-single"]) == 2
    assert "olab up" in capsys.readouterr().err
    assert cli.main(["endpoints", "nope"]) == 2


def _compose_up(lab):
    compose_lab(lab)
    args = ["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"]
    assert cli.main(args, runner=engine_runner()) == 0
    return _dep(lab, "compose-core-single")


def test_down_compose(lab):
    d = _compose_up(lab)
    r = engine_runner()
    assert cli.main(["down", "compose-core-single"], runner=r) == 0
    assert compose_calls(r) == [
        [
            "docker", "compose", "--project-directory", str(d / "compose"),
            "down", "-v", "--remove-orphans",
        ]
    ]  # fmt: skip
    assert {a[0] for a, _, _ in r.calls} == {"docker"}
    assert not d.exists()
    # The port block is free again, so the next compose lab takes it.
    assert (
        cli.main(
            ["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"], runner=engine_runner()
        )
        == 0
    )
    assert json.loads((d / "allocation.json").read_text())["port_base"] == 18000


def test_down_compose_keeps_provider_secrets_from_compose(lab):
    """Compose runs without the token of the proxmox provider in the same config."""
    compose_beside_proxmox(lab)
    assert (
        cli.main(
            ["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"], runner=engine_runner()
        )
        == 0
    )
    r = engine_runner()
    assert cli.main(["down", "compose-core-single"], runner=r) == 0
    [env] = compose_envs(r)
    assert env is not None and "PATH" in env
    assert "PROXMOX_VE_API_TOKEN" not in env


def test_down_compose_with_known_hosts(lab):
    """A container has no mgmt address, so there is no host key to forget."""
    d = _compose_up(lab)
    (lab["state"] / "known_hosts").write_text("")
    r = engine_runner()
    assert cli.main(["down", "compose-core-single"], runner=r) == 0
    assert {a[0] for a, _, _ in r.calls} == {"docker"}
    assert not d.exists()


def test_down_compose_engine_down_keeps_deployment(lab, capsys):
    d = _compose_up(lab)
    assert (
        cli.main(["down", "compose-core-single"], runner=engine_runner(compose_fails="down")) == 1
    )
    assert "olab down compose-core-single" in capsys.readouterr().err
    assert (d / "allocation.json").is_file()


def test_down_compose_after_failed_render(lab):
    d = _compose_up(lab)
    (d / "compose" / "compose.yml").unlink()
    r = engine_runner()
    assert cli.main(["down", "compose-core-single"], runner=r) == 0
    assert r.calls == []
    assert not d.exists()


def test_down_compose_without_allocation(lab):
    """Without allocation.json the provider is unknown, but the project still holds
    containers, volumes and ports, so `down` must remove it before the directory."""
    d = _compose_up(lab)
    (d / "allocation.json").unlink()
    r = engine_runner()
    assert cli.main(["down", "compose-core-single"], runner=r) == 0
    assert compose_calls(r) == [
        [
            "docker", "compose", "--project-directory", str(d / "compose"),
            "down", "-v", "--remove-orphans",
        ]
    ]  # fmt: skip
    assert not d.exists()
