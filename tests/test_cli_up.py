# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
import shlex
import shutil
import stat
from pathlib import Path

import pytest
import yaml

import olab
from olab import cli
from olab.run import RunError

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "first-lab.yml"
EXAMPLE = ROOT / "docs" / "config.example.yml"
TOKEN = "olab-test-token-9f3a1c"


class FakeRunner:
    def __init__(self, fail_on: str | None = None):
        self.calls: list[tuple[list[str], dict | None, Path | None]] = []
        self.fail_on = fail_on

    def run(self, argv, env=None, cwd=None, *, quiet=False):
        self.calls.append((list(argv), env, cwd))
        if self.fail_on and argv[0] == self.fail_on:
            raise RunError(argv, 3)

    def argv0s(self):
        return [a[0] for a, _, _ in self.non_ssh()]

    def non_ssh(self):
        return [c for c in self.calls if c[0][0] not in ("ssh", "ssh-keygen")]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """A config in tmp_path, a state dir in tmp_path and OLAB_HOME at the repo."""
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "id.pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey olab@example.net\n")
    (keys / "id").write_text("not a real key\n")
    cfg = yaml.safe_load(EXAMPLE.read_text())
    cfg["ssh_public_key"] = str(keys / "id.pub")
    cfg["ssh_private_key"] = str(keys / "id")
    cfg_path = tmp_path / "config.yml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    state = tmp_path / "state"
    monkeypatch.setenv("OLAB_CONFIG", str(cfg_path))
    monkeypatch.setenv("OLAB_STATE_DIR", str(state))
    monkeypatch.setenv("OLAB_HOME", str(ROOT))
    monkeypatch.delenv("OLAB_COLLECTIONS", raising=False)
    monkeypatch.delenv("TF_PLUGIN_CACHE_DIR", raising=False)
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", TOKEN)
    monkeypatch.setattr(cli, "_sleep", lambda s: None)
    return {"tmp": tmp_path, "state": state, "cfg": cfg, "cfg_path": cfg_path}


def _spec(tmp_path, **changes):
    data = yaml.safe_load(FIXTURE.read_text())
    data.update(changes)
    path = tmp_path / "spec" / "lab.yml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(data))
    return path


def test_up_call_order(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    assert r.argv0s() == ["tofu", "tofu", "ansible-playbook"]
    init, apply, play = (a for a, _, _ in r.non_ssh())
    assert "init" in init and "apply" in apply and "-auto-approve" in apply
    assert str(ROOT / "ansible" / "site.yml") in play
    # SSH is awaited on every host after apply and before Ansible.
    order = [a[0] for a, _, _ in r.calls]
    ssh_idx = [i for i, a in enumerate(order) if a == "ssh"]
    assert len(ssh_idx) == 3
    assert order.index("tofu") < ssh_idx[0] and ssh_idx[-1] < order.index("ansible-playbook")


def test_up_runs_post_deploy(lab):
    spec = _spec(lab["tmp"], post_deploy=["extra.yml"])
    (spec.parent / "extra.yml").write_text("---\n")
    r = FakeRunner()
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    calls = r.non_ssh()
    assert len(calls) == 4
    argv = calls[3][0]
    assert argv[0] == "ansible-playbook"
    assert str(spec.parent.resolve() / "extra.yml") in argv
    d = lab["state"] / "deployments" / "first-lab"
    assert f"@{d / 'secrets.json'}" in argv
    assert f"olab_endpoints_file={d / 'endpoints.json'}" in argv


def test_missing_post_deploy_playbook_exit_2(lab, capsys):
    spec = _spec(lab["tmp"], post_deploy=["missing.yml"])
    r = FakeRunner()
    assert cli.main(["up", "-f", str(spec)], runner=r) == 2
    assert r.calls == []
    assert "post_deploy[0]" in capsys.readouterr().err


def test_token_not_written(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    for f in lab["state"].rglob("*"):
        if f.is_file():
            assert TOKEN.encode() not in f.read_bytes(), f
    for argv, env, _ in r.calls:
        assert all(TOKEN not in a for a in argv)
        assert env is not None and "PROXMOX_VE_API_TOKEN" not in env
        if argv[0] == "tofu":
            assert env["TF_VAR_proxmox_api_token"] == TOKEN
        else:
            assert TOKEN not in json.dumps(env)


def test_validate_ok(capsys):
    assert cli.main(["validate", "-f", str(FIXTURE)]) == 0
    assert "first-lab: 3 nodes" in capsys.readouterr().out


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0
    assert olab.__version__ in capsys.readouterr().out


def test_validate_bad_spec_exit_2(tmp_path, capsys):
    bad = tmp_path / "bad.yml"
    bad.write_text("olab: 1\nname: x\ncomponents: [\n")
    assert cli.main(["validate", "-f", str(bad)]) == 2
    err = capsys.readouterr().err
    assert "Traceback" not in err and "bad.yml" in err


def test_up_missing_token_exit_2_before_tofu(lab, monkeypatch, capsys):
    monkeypatch.delenv("PROXMOX_VE_API_TOKEN")
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 2
    assert r.calls == []
    assert "PROXMOX_VE_API_TOKEN" in capsys.readouterr().err


def test_up_without_template_tells_to_prepare(lab, capsys):
    del lab["cfg"]["providers"]["proxmox"]["template_vm_id"]
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 2
    assert r.calls == []
    err = capsys.readouterr().err
    assert "olab prepare" in err and "template_vm_id" in err


def test_failed_subprocess_exit_1(lab, capsys):
    r = FakeRunner(fail_on="tofu")
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 1
    err = capsys.readouterr().err
    assert "tofu exited with code 3" in err and TOKEN not in err
    assert "partially created" in err and "olab down first-lab" in err


def test_up_kvm_has_no_token(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "kvm"], runner=r) == 0
    for argv, env, _ in r.calls:
        if argv[0] == "tofu":
            assert "TF_VAR_proxmox_api_token" not in (env or {})


def test_state_layout_and_tf_copy(lab):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    d = lab["state"] / "deployments" / "first-lab"
    for name in ("allocation.json", "secrets.json", "inventory.yml", "endpoints.json"):
        assert (d / name).is_file()
    assert stat.S_IMODE((d / "secrets.json").stat().st_mode) == 0o600
    tofu = d / "tofu"
    assert sorted(p.name for p in tofu.glob("*.tf")) == sorted(
        p.name for p in (ROOT / "providers" / "proxmox").glob("*.tf")
    )
    assert not (tofu / "tests").exists()
    assert json.loads((tofu / "olab.auto.tfvars.json").read_text())["deployment"] == "first-lab"
    secrets = json.loads((d / "secrets.json").read_text())
    # A second up keeps the secrets and refreshes the .tf files.
    (tofu / "main.tf").write_text("stale")
    (tofu / "terraform.tfstate").write_text("{}")
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    assert json.loads((d / "secrets.json").read_text()) == secrets
    assert (tofu / "main.tf").read_text() != "stale"
    assert (tofu / "terraform.tfstate").read_text() == "{}"


def test_ansible_env_and_known_hosts(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    known = lab["state"] / "known_hosts"
    play_env = r.non_ssh()[2][1]
    assert play_env["ANSIBLE_CONFIG"] == str(ROOT / "ansible" / "ansible.cfg")
    assert play_env["ANSIBLE_COLLECTIONS_PATH"] == str(ROOT / "collections")
    ssh = [a for a, _, _ in r.calls if a[0] == "ssh"][0]
    assert f"UserKnownHostsFile={known}" in ssh
    proxy = [a for a in ssh if a.startswith("ProxyCommand=")][0]
    assert f"UserKnownHostsFile={known}" in proxy
    assert proxy.endswith("-W %h:%p root@pve.example.net")
    assert not any("ProxyJump" in a for a in ssh)
    inv = yaml.safe_load((lab["state"] / "deployments" / "first-lab" / "inventory.yml").read_text())
    for h in inv["all"]["hosts"].values():
        args = shlex.split(h["ansible_ssh_common_args"])
        assert f"UserKnownHostsFile={known}" in args and proxy in args


def test_stale_host_keys_removed_before_probe(lab):
    known = lab["state"] / "known_hosts"
    known.parent.mkdir(parents=True)
    known.write_text("")
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    order = [a for a, _, _ in r.calls]
    first_ssh = next(i for i, a in enumerate(order) if a[0] == "ssh")
    removed = [a for a in order[:first_ssh] if a[0] == "ssh-keygen"]
    assert removed == [
        ["ssh-keygen", "-R", addr, "-f", str(known)]
        for addr in ("192.0.2.100", "192.0.2.101", "192.0.2.102")
    ]
    assert not any(a[0] == "ssh-keygen" for a in order[first_ssh:])


def test_no_host_key_removal_without_known_hosts(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    assert not any(a[0] == "ssh-keygen" for a, _, _ in r.calls)


def test_wrong_olab_home_allocates_nothing(lab, monkeypatch, capsys):
    monkeypatch.setenv("OLAB_HOME", str(lab["tmp"] / "nowhere"))
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 2
    assert r.calls == []
    assert not (lab["state"] / "deployments" / "first-lab" / "allocation.json").exists()
    assert "OLAB_HOME" in capsys.readouterr().err


def test_site_playbook_missing_allocates_nothing(lab, monkeypatch, capsys):
    home = lab["tmp"] / "home"
    shutil.copytree(ROOT / "providers" / "proxmox", home / "providers" / "proxmox")
    monkeypatch.setenv("OLAB_HOME", str(home))
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 2
    assert not (lab["state"] / "deployments" / "first-lab" / "allocation.json").exists()
    assert "site.yml" in capsys.readouterr().err


def test_corrupt_secrets_exit_2(lab, capsys):
    d = lab["state"] / "deployments" / "first-lab"
    d.mkdir(parents=True)
    (d / "secrets.json").write_text("{not json")
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 2
    assert r.calls == []
    err = capsys.readouterr().err
    assert str(d / "secrets.json") in err and "Traceback" not in err


def test_existing_secrets_rechmod(lab):
    d = lab["state"] / "deployments" / "first-lab"
    d.mkdir(parents=True)
    keep = {"postgres_password": "a", "opennms_datasource_db_password": "b"}
    (d / "secrets.json").write_text(json.dumps(keep))
    (d / "secrets.json").chmod(0o644)
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    assert stat.S_IMODE((d / "secrets.json").stat().st_mode) == 0o600
    assert json.loads((d / "secrets.json").read_text()) == keep


def test_tofu_inherits_plugin_cache(lab, monkeypatch):
    monkeypatch.setenv("TF_PLUGIN_CACHE_DIR", str(lab["tmp"] / "cache"))
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    tofu_env = r.non_ssh()[0][1]
    assert tofu_env["TF_PLUGIN_CACHE_DIR"] == str(lab["tmp"] / "cache")


def test_ssh_wait_retries_then_fails(lab, capsys):
    class SshDown(FakeRunner):
        def run(self, argv, env=None, cwd=None, *, quiet=False):
            super().run(argv, env, cwd, quiet=quiet)
            if argv[0] == "ssh":
                assert quiet
                raise RunError(argv, 255, output="kex\nssh: connect to host port 22: refused")

    r = SshDown()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 1
    assert len([a for a, _, _ in r.calls if a[0] == "ssh"]) == cli.SSH_ATTEMPTS
    assert "ansible-playbook" not in r.argv0s()
    err = capsys.readouterr().err
    assert "first-lab-database" in err and "connect to host port 22: refused" in err
    assert "kex" not in err and "partially created" in err


def test_up_prints_endpoints_summary(lab, capsys):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    out = capsys.readouterr().out
    assert "first-lab-core" in out and "192.0.2.101" in out and "8980" in out


def test_python_dash_m(lab):
    import subprocess
    import sys

    p = subprocess.run(
        [sys.executable, "-m", "olab", "validate", "-f", str(FIXTURE)],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert p.returncode == 0, p.stderr
    assert "first-lab: 3 nodes" in p.stdout
