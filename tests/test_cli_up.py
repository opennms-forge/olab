# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import json
import shlex
import shutil
import stat

import pytest
import yaml

import olab
import olab.config
from olab import cli
from olab.run import RunError
from olab.secrets import KEYS
from tests.helpers import FIXTURE, ROOT, TOKEN, FakeRunner, _spec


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
    d = lab["state"] / "deployments" / "core-single"
    assert f"@{d / 'secrets.json'}" in argv
    assert f"olab_endpoints_file={d / 'endpoints.json'}" in argv


def test_missing_post_deploy_playbook_exit_2(lab, capsys):
    spec = _spec(lab["tmp"], post_deploy=["missing.yml"])
    r = FakeRunner()
    assert cli.main(["up", "-f", str(spec)], runner=r) == 2
    assert r.calls == []
    assert "post_deploy[0]" in capsys.readouterr().err


def test_up_without_monitoring_writes_only_db_secrets(lab):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    d = lab["state"] / "deployments" / "core-single"
    assert set(json.loads((d / "secrets.json").read_text())) == set(KEYS)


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
    assert "core-single: 3 nodes" in capsys.readouterr().out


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
    assert "partially created" in err and "olab down core-single" in err


def test_up_kvm_has_no_token(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "kvm"], runner=r) == 0
    for argv, env, _ in r.calls:
        if argv[0] == "tofu":
            assert "TF_VAR_proxmox_api_token" not in (env or {})


def test_state_layout_and_tf_copy(lab):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    d = lab["state"] / "deployments" / "core-single"
    for name in ("allocation.json", "secrets.json", "inventory.yml", "endpoints.json"):
        assert (d / name).is_file()
    assert stat.S_IMODE((d / "secrets.json").stat().st_mode) == 0o600
    tofu = d / "tofu"
    assert sorted(p.name for p in tofu.glob("*.tf")) == sorted(
        p.name for p in (ROOT / "providers" / "proxmox").glob("*.tf")
    )
    assert not (tofu / "tests").exists()
    assert json.loads((tofu / "olab.auto.tfvars.json").read_text())["deployment"] == "core-single"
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
    inv = yaml.safe_load(
        (lab["state"] / "deployments" / "core-single" / "inventory.yml").read_text()
    )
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
    assert not (lab["state"] / "deployments" / "core-single" / "allocation.json").exists()
    assert "OLAB_HOME" in capsys.readouterr().err


def test_site_playbook_missing_allocates_nothing(lab, monkeypatch, capsys):
    home = lab["tmp"] / "home"
    shutil.copytree(ROOT / "providers" / "proxmox", home / "providers" / "proxmox")
    monkeypatch.setenv("OLAB_HOME", str(home))
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 2
    assert not (lab["state"] / "deployments" / "core-single" / "allocation.json").exists()
    assert "site.yml" in capsys.readouterr().err


def test_corrupt_secrets_exit_2(lab, capsys):
    d = lab["state"] / "deployments" / "core-single"
    d.mkdir(parents=True)
    (d / "secrets.json").write_text("{not json")
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 2
    assert r.calls == []
    err = capsys.readouterr().err
    assert str(d / "secrets.json") in err and "Traceback" not in err


def test_existing_secrets_rechmod(lab):
    d = lab["state"] / "deployments" / "core-single"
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
    assert "core-single-database" in err and "connect to host port 22: refused" in err
    assert "kex" not in err and "partially created" in err


def test_up_prints_endpoints_summary(lab, capsys):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    out = capsys.readouterr().out
    assert "core-single-core" in out and "192.0.2.101" in out and "8980" in out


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
    assert "core-single: 3 nodes" in p.stdout


def test_kvm_pool_path_parses_dir_pool(lab):
    cfg = cli.load_config()
    pcfg = cfg.provider("kvm")
    r = FakeRunner()
    assert cli._kvm_pool_path(r, pcfg, cfg) == "/storage"
    argv, env, _ = r.calls[0]
    assert argv[0] == "ssh" and argv[-3:] == ["virsh", "pool-dumpxml", pcfg.storage_pool]
    assert "root@kvm.example.net" in argv
    assert "PROXMOX_VE_API_TOKEN" not in env


def test_kvm_pool_path_rejects_logical_pool(lab):
    cfg = cli.load_config()
    xml = "<pool type='logical'><name>default</name><target><path>/dev/vg0</path></target></pool>"
    r = FakeRunner(stdout={"ssh": xml})
    with pytest.raises(olab.config.ConfigError):
        cli._kvm_pool_path(r, cfg.provider("kvm"), cfg)


def test_kvm_pool_path_rejects_missing_path(lab):
    cfg = cli.load_config()
    r = FakeRunner(stdout={"ssh": "<pool type='dir'><name>default</name></pool>"})
    with pytest.raises(olab.config.ConfigError):
        cli._kvm_pool_path(r, cfg.provider("kvm"), cfg)


def test_up_kvm_logical_pool_exit_2_before_tofu(lab, capsys):
    xml = "<pool type='logical'><name>default</name></pool>"
    r = FakeRunner(stdout={"ssh": xml})
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "kvm"], runner=r) == 2
    assert r.argv0s() == []


def test_up_kvm_resolves_pool_before_tofu(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "kvm"], runner=r) == 0
    first = r.calls[0][0]
    assert first[0] == "ssh" and "pool-dumpxml" in first
    assert [a[0] for a, _, _ in r.calls].index("tofu") > 0
    tfvars = next(lab["state"].rglob("olab.auto.tfvars.json"))
    base = json.loads(tfvars.read_text())["base_volume"]
    assert base == "/storage/olab-ubuntu-26.04-20260927.qcow2"


def test_up_proxmox_makes_no_pool_call(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    assert not any("pool-dumpxml" in a for a, _, _ in r.calls)


def test_up_vmware_without_template_tells_to_prepare(lab, monkeypatch, capsys):
    monkeypatch.setenv("VSPHERE_PASSWORD", "vcenter-not-a-real-password")
    lab["cfg"]["providers"]["vmware"]["template"] = None
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "vmware"], runner=r) == 2
    assert r.calls == []
    err = capsys.readouterr().err
    assert "olab prepare" in err and "providers.vmware.template" in err


def test_up_vmware_needs_password_before_tofu(lab, monkeypatch, capsys):
    monkeypatch.delenv("VSPHERE_PASSWORD", raising=False)
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "vmware"], runner=r) == 2
    assert r.calls == []
    assert "VSPHERE_PASSWORD" in capsys.readouterr().err


def test_up_with_monitoring_adds_monitoring_secrets(lab):
    lab["cfg"]["providers"]["proxmox"]["outside"] = {"bridge": "vmbr2", "vlan": 20}
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    spec = ROOT / "tests" / "fixtures" / "core-kafka-monitor.yml"
    addrs = json.dumps({"monitor": {"ens21": ["203.0.113.77"]}})
    assert cli.main(["up", "-f", str(spec)], runner=FakeRunner(stdout={"tofu": addrs})) == 0
    d = lab["state"] / "deployments" / "core-kafka-monitor"
    assert set(json.loads((d / "secrets.json").read_text())) == set(KEYS) | {
        "grafana_admin_password",
        "pgadmin_admin_password",
    }


def test_up_refuses_monitoring_without_outside(lab, capsys):
    spec = ROOT / "tests" / "fixtures" / "core-kafka-monitor.yml"
    r = FakeRunner()
    assert cli.main(["up", "-f", str(spec)], runner=r) == 2
    assert r.calls == []
    assert not (lab["state"] / "deployments" / "core-kafka-monitor").exists()
    err = capsys.readouterr().err
    assert "no outside network" in err and "providers.proxmox.outside" in err


def test_up_monitoring_without_outside_address_is_partial(lab, monkeypatch, capsys):
    monkeypatch.setattr(cli, "SSH_ATTEMPTS", 2)
    monkeypatch.setattr("olab.outside._sleep", lambda s: None)
    lab["cfg"]["providers"]["proxmox"]["outside"] = {"bridge": "vmbr2", "vlan": 20}
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    spec = ROOT / "tests" / "fixtures" / "core-kafka-monitor.yml"
    r = FakeRunner(stdout={"tofu": "{}"})
    assert cli.main(["up", "-f", str(spec)], runner=r) == 1
    err = capsys.readouterr().err
    assert "core-kafka-monitor-monitor got no outside address on ens21 after 2 attempts" in err
    assert "partially created" in err
    assert "ansible-playbook" not in r.argv0s()


def _monitoring_up(lab, runner_cls=FakeRunner):
    lab["cfg"]["providers"]["proxmox"]["outside"] = {"bridge": "vmbr2", "vlan": 20}
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    spec = ROOT / "tests" / "fixtures" / "core-kafka-monitor.yml"
    r = runner_cls(stdout={"tofu": json.dumps({"monitor": {"ens21": ["203.0.113.77"]}})})
    return spec, r


def test_up_waits_for_monitor_first(lab, capsys):
    spec, r = _monitoring_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    waits = [a for a, _, _ in r.calls if a[0] == "ssh"]
    first = waits[0]
    assert "olab@203.0.113.77" in first
    assert not any(a.startswith("ProxyCommand=") for a in first)
    assert len(waits) == 6
    for argv in waits[1:]:
        proxy = [a for a in argv if a.startswith("ProxyCommand=")]
        assert len(proxy) == 1 and proxy[0].endswith("-W %h:%p olab@203.0.113.77")
    assert "jump host olab@203.0.113.77" in capsys.readouterr().out
    d = lab["state"] / "deployments" / "core-kafka-monitor"
    inv = yaml.safe_load((d / "inventory.yml").read_text())
    assert inv["all"]["hosts"]["core-kafka-monitor-monitor"]["ansible_host"] == "203.0.113.77"
    ep = json.loads((d / "endpoints.json").read_text())
    assert ep["components"]["monitor"]["urls"]["grafana"] == "https://203.0.113.77/grafana/"


def test_up_forgets_outside_host_key(lab):
    known = lab["state"] / "known_hosts"
    known.parent.mkdir(parents=True)
    known.write_text("")
    spec, r = _monitoring_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    removed = [a[2] for a, _, _ in r.calls if a[0] == "ssh-keygen"]
    assert "203.0.113.77" in removed


def test_up_summary_shows_monitor_outside_and_urls(lab, capsys):
    spec, r = _monitoring_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    out = capsys.readouterr().out.splitlines()
    mon = next(line for line in out if line.startswith("  monitor "))
    assert "203.0.113.77" in mon and "192.0.2." not in mon
    i = out.index(mon)
    assert out[i + 1] == "    https://203.0.113.77/grafana/"
    urls = [line.strip() for line in out[i + 1 :] if line.startswith("    https://")]
    assert len(urls) == 7


def test_up_refuses_fixed_outside_in_mgmt(lab, tmp_path, capsys):
    lab["cfg"]["providers"]["proxmox"]["outside"] = {"bridge": "vmbr2", "vlan": 20}
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    data = yaml.safe_load((ROOT / "tests" / "fixtures" / "core-kafka-monitor.yml").read_text())
    data["components"]["monitor"]["outside"] = {
        "address": "192.0.2.250/24",
        "gateway": "192.0.2.1",
        "dns": ["192.0.2.1"],
    }
    path = tmp_path / "fixed.yml"
    path.write_text(yaml.safe_dump(data))
    r = FakeRunner()
    assert cli.main(["up", "-f", str(path)], runner=r) == 2
    assert r.calls == []
    err = capsys.readouterr().err
    assert "components.monitor.outside.address" in err and "mgmt" in err


def test_up_refuses_fixed_outside_in_internal_block(lab, tmp_path, capsys):
    lab["cfg"]["providers"]["proxmox"]["outside"] = {"bridge": "vmbr2", "vlan": 20}
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    data = yaml.safe_load((ROOT / "tests" / "fixtures" / "core-kafka-monitor.yml").read_text())
    data["components"]["monitor"]["outside"] = {
        "address": "198.18.200.5/24",
        "gateway": "198.18.200.1",
        "dns": ["198.18.200.1"],
    }
    path = tmp_path / "fixed.yml"
    path.write_text(yaml.safe_dump(data))
    r = FakeRunner()
    assert cli.main(["up", "-f", str(path)], runner=r) == 2
    assert r.calls == []
    err = capsys.readouterr().err
    assert "components.monitor.outside.address" in err and "internal" in err
