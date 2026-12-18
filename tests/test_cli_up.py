# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import copy
import json
import shlex
import shutil
import stat
from dataclasses import replace
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from types import SimpleNamespace

import pytest
import yaml

from olab import __version__, cli
from olab.config import ConfigError
from olab.kinds import KINDS
from olab.run import RunError
from olab.secrets import KEYS
from olab.spec import load_spec
from tests.helpers import (
    COMPOSE_FIXTURE,
    EXAMPLE_API,
    EXAMPLE_INVENTORY,
    FIXTURE,
    GLIBC_ERROR,
    OUTSIDE_API,
    POOL_XML,
    ROOT,
    TOKEN,
    FakeInventory,
    FakeRunner,
    _gateway_up,
    _spec,
    compose_beside_proxmox,
    compose_calls,
    compose_envs,
    compose_lab,
    engine_runner,
    fake_engine,
    gateway_spec_file,
    is_gate_probe,
    kvm_host,
    remote_command,
)


def test_up_call_order(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    assert r.argv0s() == ["tofu", "tofu", "ansible-playbook"]
    init, apply, play = (a for a, _, _ in r.non_ssh())
    assert "init" in init and "apply" in apply and "-auto-approve" in apply
    assert str(ROOT / "ansible" / "site.yml") in play
    # SSH is awaited on every host after apply and before Ansible.
    order = [a[0] for a, _, _ in r.after_gate()]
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
    assert __version__ in capsys.readouterr().out


def test_validate_bad_spec_exit_2(tmp_path, capsys):
    bad = tmp_path / "bad.yml"
    bad.write_text("olab: 2\nname: x\ncomponents: [\n")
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
    r = FakeRunner(stdout={"ssh": kvm_host()})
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
    ssh = [a for a, _, _ in r.after_gate() if a[0] == "ssh"][0]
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
    order = [a for a, _, _ in r.after_gate()]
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
    assert r.non_ssh() == []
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
    assert r.non_ssh() == []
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
            if argv[0] == "ssh" and not is_gate_probe(argv):
                assert quiet
                raise RunError(argv, 255, output="kex\nssh: connect to host port 22: refused")

    r = SshDown()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 1
    assert len([a for a, _, _ in r.after_gate() if a[0] == "ssh"]) == cli.SSH_ATTEMPTS
    assert "ansible-playbook" not in r.argv0s()
    err = capsys.readouterr().err
    assert "core-single-database" in err and "connect to host port 22: refused" in err
    assert "kex" not in err and "partially created" in err


def test_up_prints_endpoints_summary(lab, capsys):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    out = capsys.readouterr().out
    assert "core-single-core" in out and "192.0.2.101" in out and "8443" in out
    lines = out.splitlines()
    core = next(i for i, line in enumerate(lines) if "core-single-core" in line)
    assert lines[core + 1].strip() == "https://192.0.2.101:8443/opennms/"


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
    assert argv[0] == "ssh"
    assert argv[-5:] == ["virsh", "--connect", "qemu:///system", "pool-dumpxml", pcfg.storage_pool]
    assert "root@kvm.example.net" in argv
    assert "PROXMOX_VE_API_TOKEN" not in env


def test_kvm_pool_path_rejects_logical_pool(lab):
    cfg = cli.load_config()
    xml = "<pool type='logical'><name>default</name><target><path>/dev/vg0</path></target></pool>"
    r = FakeRunner(stdout={"ssh": xml})
    with pytest.raises(ConfigError):
        cli._kvm_pool_path(r, cfg.provider("kvm"), cfg)


def test_kvm_pool_path_rejects_missing_path(lab):
    cfg = cli.load_config()
    r = FakeRunner(stdout={"ssh": "<pool type='dir'><name>default</name></pool>"})
    with pytest.raises(ConfigError):
        cli._kvm_pool_path(r, cfg.provider("kvm"), cfg)


def test_up_kvm_logical_pool_exit_2_before_tofu(lab, capsys):
    xml = "<pool type='logical'><name>default</name></pool>"
    r = FakeRunner(stdout={"ssh": kvm_host({"pool-dumpxml": xml})})
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "kvm"], runner=r) == 2
    assert r.argv0s() == []


def test_up_kvm_resolves_pool_before_tofu(lab):
    r = FakeRunner(stdout={"ssh": kvm_host({"pool-dumpxml": POOL_XML})})
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "kvm"], runner=r) == 0
    calls = [a for a, _, _ in r.calls]
    # The gate runs pool-dumpxml as one remote command; the pool path lookup as argv parts.
    lookup = next(i for i, a in enumerate(calls) if "pool-dumpxml" in a)
    assert calls[lookup][0] == "ssh"
    assert [a[0] for a in calls].index("tofu") > lookup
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


VSPHERE_PASSWORD = "vcenter-not-a-real-password"


def test_up_vmware_gate_passes_and_runs_tofu(lab, monkeypatch):
    monkeypatch.setenv("VSPHERE_PASSWORD", VSPHERE_PASSWORD)
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "vmware"], runner=r) == 0
    assert lab["vsphere"].calls == [("vcenter.example.net", "olab@vsphere.local", False)]
    assert lab["api"].calls == []
    probes = r.gate_probes()
    assert [remote_command(a) for a, _, _ in probes] == ["true"]
    assert r.calls.index(probes[0]) < [a[0] for a, _, _ in r.calls].index("tofu")
    assert r.argv0s() == ["tofu", "tofu", "ansible-playbook"]
    for argv, env, _ in r.calls:
        if argv[0] != "tofu":
            assert env is None or VSPHERE_PASSWORD not in json.dumps(env)
    tofu_env = next(env for a, env, _ in r.calls if a[0] == "tofu")
    assert tofu_env["TF_VAR_vsphere_password"] == VSPHERE_PASSWORD


def test_up_vmware_gate_stops_before_tofu_on_missing_template(lab, monkeypatch, capsys):
    monkeypatch.setenv("VSPHERE_PASSWORD", VSPHERE_PASSWORD)
    data = copy.deepcopy(EXAMPLE_INVENTORY)
    data["dc1"]["templates"] = {}
    lab["vsphere"](FakeInventory(data))
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "vmware"], runner=r) == 2
    assert r.argv0s() == []
    err = capsys.readouterr().err
    hint = "template olab-ubuntu-26.04-20260927 not deployed, run olab prepare --provider vmware"
    assert f"check failed: {hint}" in err
    assert "providers.vmware.template" in err
    assert VSPHERE_PASSWORD not in err


STATIC_OUT = {"address": "192.0.2.10/24", "gateway": "192.0.2.1", "dns": ["192.0.2.1"]}


def _vmware_without_jump_host(lab, monkeypatch):
    monkeypatch.setenv("VSPHERE_PASSWORD", VSPHERE_PASSWORD)
    vmw = lab["cfg"]["providers"]["vmware"]
    del vmw["jump_host"]
    vmw["outside"] = {"portgroup": "PG-LAB-OUT"}
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))


def test_up_vmware_gateway_lab_without_jump_host(lab, monkeypatch):
    _vmware_without_jump_host(lab, monkeypatch)
    spec = gateway_spec_file(lab["tmp"], STATIC_OUT)
    r = FakeRunner()
    assert cli.main(["up", "-f", str(spec), "--provider", "vmware"], runner=r) == 0
    assert r.gate_probes() == []
    assert "tofu" in r.argv0s()
    [endpoints] = lab["state"].rglob("endpoints.json")
    assert json.loads(endpoints.read_text())["jump_host"] == "olab@192.0.2.10"


def _gateway_apply_fails(gw: str = "tainted", address: str = 'vsphere_virtual_machine.vm["gw"]'):
    """A runner whose targeted gateway apply fails, with the gateway VM `gw` in tofu's state.

    `gw` is "tainted" (a create that failed after the VM existed), "healthy" (a VM from an
    earlier `olab up`), "other-tainted" (healthy, beside a lab VM an earlier full apply left
    tainted), "absent" or "unreadable" (`tofu show` fails).
    """

    def fails(argv):
        targeted = "apply" in argv and any(a.startswith("-target=") for a in argv)
        return targeted or (gw == "unreadable" and "show" in argv)

    def show(argv):
        if gw == "absent":
            return json.dumps({"format_version": "1.0"})
        vm = {"address": address, "type": "vsphere_virtual_machine", "values": {}}
        if gw == "tainted":
            vm["tainted"] = True
        vms = [vm]
        if gw == "other-tainted":
            core = 'vsphere_virtual_machine.vm["core"]'
            vms.append({"address": core, "type": "vsphere_virtual_machine", "tainted": True})
        return json.dumps({"values": {"root_module": {"resources": vms}}})

    return FakeRunner(fail_on=fails, stdout={"tofu": show})


def _state_calls(r):
    return [a for a, _, _ in r.calls if a[0] == "tofu" and "show" in a]


def test_up_vmware_dhcp_gateway_gets_no_lease(lab, monkeypatch, capsys):
    _vmware_without_jump_host(lab, monkeypatch)
    spec = gateway_spec_file(lab["tmp"])
    r = _gateway_apply_fails()
    assert cli.main(["up", "-f", str(spec), "--provider", "vmware"], runner=r) == 1
    last = capsys.readouterr().err.strip().splitlines()[-1]
    assert "the gateway gw got no DHCP lease on PG-LAB-OUT within 5 minutes" in last
    assert "components.gw.outside.address" in last
    assert "is partially created" in last
    assert [a[-2:] for a in _state_calls(r)] == [["show", "-json"]]


@pytest.mark.parametrize("gw", ["absent", "healthy", "other-tainted", "unreadable"])
def test_up_vmware_dhcp_gateway_other_failure_unchanged(lab, monkeypatch, capsys, gw):
    """A VM never created, one from an earlier `olab up` the apply did not touch (also when
    another lab VM is tainted), or a state that cannot be read: tofu's own error stands."""
    _vmware_without_jump_host(lab, monkeypatch)
    spec = gateway_spec_file(lab["tmp"])
    r = _gateway_apply_fails(gw)
    assert cli.main(["up", "-f", str(spec), "--provider", "vmware"], runner=r) == 1
    err = capsys.readouterr().err
    assert "tofu exited with code 3; deployment lab is partially created" in err
    assert "DHCP" not in err


def test_up_vmware_static_gateway_apply_fails(lab, monkeypatch, capsys):
    _vmware_without_jump_host(lab, monkeypatch)
    spec = gateway_spec_file(lab["tmp"], STATIC_OUT)
    r = _gateway_apply_fails()
    assert cli.main(["up", "-f", str(spec), "--provider", "vmware"], runner=r) == 1
    assert "DHCP" not in capsys.readouterr().err
    assert _state_calls(r) == []


def test_up_proxmox_gateway_apply_fails_unchanged(lab, capsys):
    spec, _ = _gateway_up(lab)
    r = _gateway_apply_fails(address='proxmox_virtual_environment_vm.vm["gw"]')
    assert cli.main(["up", "-f", str(spec)], runner=r) == 1
    assert "DHCP" not in capsys.readouterr().err
    assert _state_calls(r) == []


def test_up_vmware_without_jump_host_refuses_a_spec_without_gateway(lab, monkeypatch, capsys):
    _vmware_without_jump_host(lab, monkeypatch)
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "vmware"], runner=r) == 2
    assert r.calls == [] and lab["vsphere"].calls == []
    err = capsys.readouterr().err
    assert "only a spec with a gateway component can run on this provider" in err
    assert "providers.vmware.jump_host" in err


def test_up_vmware_without_jump_host_refuses_external_hosts(lab, monkeypatch, capsys):
    _vmware_without_jump_host(lab, monkeypatch)
    spec = gateway_spec_file(lab["tmp"], STATIC_OUT)
    data = yaml.safe_load(spec.read_text())
    data["external"] = {"ext1": {"address": "192.0.2.50", "user": "admin"}}
    spec.write_text(yaml.safe_dump(data))
    r = FakeRunner()
    assert cli.main(["up", "-f", str(spec), "--provider", "vmware"], runner=r) == 2
    assert r.calls == [] and lab["vsphere"].calls == []
    err = capsys.readouterr().err
    assert "olab reaches external hosts through it" in err
    assert "providers.vmware.jump_host" in err


def test_up_with_monitoring_adds_monitoring_secrets(lab):
    lab["cfg"]["providers"]["proxmox"]["outside"] = {"bridge": "vmbr2", "vlan": 20}
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))
    lab["api"](OUTSIDE_API)
    spec = ROOT / "tests" / "fixtures" / "core-kafka-monitor.yml"
    addrs = json.dumps({"monitor": {"ens21": ["203.0.113.77"]}})
    assert cli.main(["up", "-f", str(spec)], runner=FakeRunner(stdout={"tofu": addrs})) == 0
    d = lab["state"] / "deployments" / "core-kafka-monitor"
    assert set(json.loads((d / "secrets.json").read_text())) == set(KEYS) | {
        "grafana_admin_password",
        "pgadmin_admin_password",
    }


def _applies(r):
    return [a for a, _, _ in r.calls if a[0] == "tofu" and "apply" in a]


def test_up_refuses_gateway_without_outside(lab, capsys):
    spec = gateway_spec_file(lab["tmp"])
    r = FakeRunner()
    assert cli.main(["up", "-f", str(spec)], runner=r) == 2
    assert r.calls == []
    assert not (lab["state"] / "deployments" / "lab").exists()
    err = capsys.readouterr().err
    assert "the spec has a gateway component but the provider has no outside network" in err
    assert "providers.proxmox.outside" in err


def test_up_applies_the_gateway_first(lab):
    spec, r = _gateway_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    applies = _applies(r)
    assert len(applies) == 2
    assert applies[0][-1] == '-target=proxmox_virtual_environment_vm.vm["gw"]'
    assert not any(a.startswith("-target") for a in applies[1])


def test_up_waits_for_gateway_nat_before_the_full_apply(lab):
    known = lab["state"] / "known_hosts"
    known.parent.mkdir(parents=True)
    known.write_text("")
    spec, r = _gateway_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    calls = [a for a, _, _ in r.after_gate()]
    target = next(i for i, a in enumerate(calls) if any(x.startswith("-target") for x in a))
    lookup = next(i for i, a in enumerate(calls) if a[:1] == ["tofu"] and "output" in a)
    forget = calls.index(["ssh-keygen", "-R", "203.0.113.77", "-f", str(known)])
    ready = next(i for i, a in enumerate(calls) if a[0] == "ssh")
    full = next(i for i, a in enumerate(calls) if a[:1] == ["tofu"] and "apply" in a and i > ready)
    assert target < lookup < forget < ready < full
    probe = calls[ready]
    assert "olab@203.0.113.77" in probe
    assert not any(a.startswith("ProxyCommand=") for a in probe)
    assert "cloud-init status --wait" in probe[-1]
    assert "systemctl is-active" in probe[-1] and "olab-gateway.service" in probe[-1]


def test_up_gateway_nat_never_up_is_partial(lab, capsys):
    class NatDown(FakeRunner):
        def run(self, argv, env=None, cwd=None, *, quiet=False, capture=False):
            out = super().run(argv, env, cwd, quiet=quiet, capture=capture)
            if argv[0] == "ssh" and not is_gate_probe(argv):
                raise RunError(argv, 3, output="inactive")
            return out

    spec, r = _gateway_up(lab, runner_cls=NatDown)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 1
    assert len([a for a, _, _ in r.after_gate() if a[0] == "ssh"]) == cli.SSH_ATTEMPTS
    assert len(_applies(r)) == 1
    assert "ansible-playbook" not in r.argv0s()
    err = capsys.readouterr().err
    assert "lab-gw (203.0.113.77)" in err and "NAT never came up" in err
    assert "partially created" in err


def test_up_rerun_on_a_running_gateway_lab_is_a_no_op(lab):
    spec, r = _gateway_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    d = lab["state"] / "deployments" / "lab"
    alloc = (d / "allocation.json").read_text()
    tfvars = (d / "tofu" / "olab.auto.tfvars.json").read_text()
    _, again = _gateway_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=again) == 0
    assert (d / "allocation.json").read_text() == alloc
    assert (d / "tofu" / "olab.auto.tfvars.json").read_text() == tfvars
    assert _applies(again) == _applies(r)


def test_up_gateway_without_outside_address_is_partial(lab, monkeypatch, capsys):
    monkeypatch.setattr("olab.outside.SSH_ATTEMPTS", 2)
    monkeypatch.setattr("olab.outside._sleep", lambda s: None)
    spec, _ = _gateway_up(lab)
    r = FakeRunner(stdout={"tofu": "{}"})
    assert cli.main(["up", "-f", str(spec)], runner=r) == 1
    err = capsys.readouterr().err
    assert "lab-gw got no outside address on ens19 after 2 attempts" in err
    assert "partially created" in err
    assert "ansible-playbook" not in r.argv0s()


def test_up_waits_for_gateway_first(lab, capsys):
    spec, r = _gateway_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    # The NAT readiness probe, then the gateway, then three lab VMs behind it.
    waits = [a for a, _, _ in r.after_gate() if a[0] == "ssh"]
    assert len(waits) == 5
    for argv in waits[:2]:
        assert "olab@203.0.113.77" in argv
        assert not any(a.startswith("ProxyCommand=") for a in argv)
    for argv in waits[2:]:
        proxy = [a for a in argv if a.startswith("ProxyCommand=")]
        assert len(proxy) == 1 and proxy[0].endswith("-W %h:%p olab@203.0.113.77")
    assert "jump host olab@203.0.113.77" in capsys.readouterr().out
    d = lab["state"] / "deployments" / "lab"
    inv = yaml.safe_load((d / "inventory.yml").read_text())
    assert inv["all"]["hosts"]["lab-gw"]["ansible_host"] == "203.0.113.77"
    ep = json.loads((d / "endpoints.json").read_text())
    assert ep["components"]["gw"]["hosts"][0]["outside"] == "203.0.113.77"


def test_up_forgets_outside_host_key(lab):
    known = lab["state"] / "known_hosts"
    known.parent.mkdir(parents=True)
    known.write_text("")
    spec, r = _gateway_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    removed = [a[2] for a, _, _ in r.calls if a[0] == "ssh-keygen"]
    assert "203.0.113.77" in removed


def test_up_summary_shows_gateway_outside(lab, capsys):
    spec, r = _gateway_up(lab)
    assert cli.main(["up", "-f", str(spec)], runner=r) == 0
    out = capsys.readouterr().out.splitlines()
    gw = next(line for line in out if line.startswith("  gw "))
    assert "lab-gw" in gw and "203.0.113.77" in gw and "198.18." not in gw


def _fixed(address):
    gateway = str(IPv4Interface(address).network.network_address + 1)
    return {"address": address, "gateway": gateway, "dns": [gateway]}


def _fixed_outside(lab, address):
    spec, _ = _gateway_up(lab, _fixed(address))
    r = FakeRunner()
    return cli.main(["up", "-f", str(spec)], runner=r), r


def test_up_refuses_fixed_outside_in_mgmt_range(lab, capsys):
    code, r = _fixed_outside(lab, "192.0.2.150/24")
    assert code == 2 and r.calls == []
    err = capsys.readouterr().err
    assert "components.gw.outside.address" in err and "192.0.2.100-192.0.2.199" in err


def test_up_refuses_fixed_outside_in_internal_block(lab, capsys):
    code, r = _fixed_outside(lab, "198.18.200.5/24")
    assert code == 2 and r.calls == []
    err = capsys.readouterr().err
    assert "components.gw.outside.address" in err and "internal" in err


def _check_pcfg():
    mgmt = SimpleNamespace(
        cidr=IPv4Network("198.51.100.0/24"),
        range_start=IPv4Address("198.51.100.176"),
        range_end=IPv4Address("198.51.100.239"),
        gateway=IPv4Address("198.51.100.1"),
        dns=[IPv4Address("198.51.100.1"), IPv4Address("198.51.100.53")],
    )
    return SimpleNamespace(mgmt=mgmt, internal_cidr=IPv4Network("198.18.0.0/16"))


def _fixed_spec(tmp_path, address):
    return load_spec(gateway_spec_file(tmp_path, _fixed(address)))


def test_fixed_outside_in_mgmt_range_is_refused(tmp_path):
    with pytest.raises(ConfigError) as e:
        cli._check_outside_address(_fixed_spec(tmp_path, "198.51.100.180/24"), _check_pcfg())
    assert e.value.path == "components.gw.outside.address"


def test_fixed_outside_in_mgmt_cidr_outside_range_passes(tmp_path):
    cli._check_outside_address(_fixed_spec(tmp_path, "198.51.100.250/24"), _check_pcfg())


@pytest.mark.parametrize(
    ("address", "reason"),
    [
        ("198.51.100.0/24", "network address"),
        ("198.51.100.255/24", "broadcast address"),
        ("198.51.100.1/24", "mgmt gateway"),
        ("198.51.100.53/24", "mgmt DNS server"),
    ],
)
def test_fixed_outside_on_mgmt_infrastructure_is_refused(tmp_path, address, reason):
    with pytest.raises(ConfigError) as e:
        cli._check_outside_address(_fixed_spec(tmp_path, address), _check_pcfg())
    assert e.value.path == "components.gw.outside.address"
    assert reason in str(e.value)


@pytest.mark.parametrize(
    ("provider", "address"),
    [
        ("proxmox", 'proxmox_virtual_environment_vm.vm["gw"]'),
        ("kvm", 'libvirt_domain.vm["gw"]'),
        ("vmware", 'vsphere_virtual_machine.vm["gw"]'),
    ],
)
def test_gateway_target_per_provider(provider, address):
    assert cli._vm_resource(provider, "gw") == address


def _numa_lab(lab, provider="proxmox"):
    lab["cfg"]["providers"][provider]["numa"] = [
        {"cpus": "0-3", "memory_gib": 32},
        {"cpus": "4-7", "memory_gib": 32},
    ]
    lab["cfg_path"].write_text(yaml.safe_dump(lab["cfg"]))


def _taskset_calls(r):
    return [(a, env) for a, env, _ in r.calls if a[0] == "ssh" and "taskset" in a[-1]]


def test_up_numa_pins_each_vm_over_jump_host(lab, capsys):
    _numa_lab(lab)
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    out = capsys.readouterr().out
    assert "core-single-core" in out and "numa node 1  cpus 4-7" in out
    alloc = json.loads(next(lab["state"].rglob("allocation.json")).read_text())
    by_key = {n["key"]: n for n in alloc["nodes"]}
    pins = _taskset_calls(r)
    assert len(pins) == len(by_key)
    for argv, env in pins:
        assert argv[-2] == "root@pve.example.net"
        assert "PROXMOX_VE_API_TOKEN" not in env and TOKEN not in json.dumps(env)
    core = by_key["core"]
    assert any(
        a[-1]
        == (
            "taskset --cpu-list --all-tasks --pid 4-7 "
            f'"$(cat /var/run/qemu-server/{core["vm_id"]}.pid)"'
        )
        for a, _ in pins
    )
    order = [a for a, _, _ in r.calls]
    last_apply = max(i for i, a in enumerate(order) if a[0] == "tofu" and "apply" in a)
    first_pin = min(i for i, a in enumerate(order) if a[0] == "ssh" and "taskset" in a[-1])
    first_play = min(i for i, a in enumerate(order) if a[0] == "ansible-playbook")
    assert last_apply < first_pin < first_play


def test_up_numa_pin_failure_is_partial(lab, capsys):
    _numa_lab(lab)
    r = FakeRunner(fail_on=lambda a: a[0] == "ssh" and not is_gate_probe(a))
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 1
    assert "partially created" in capsys.readouterr().err


def test_up_without_numa_runs_no_taskset(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    assert _taskset_calls(r) == []


def test_up_kvm_numa_runs_no_taskset(lab, capsys):
    _numa_lab(lab, "kvm")
    r = FakeRunner(stdout={"ssh": kvm_host()})
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "kvm"], runner=r) == 0
    assert "numa node" in capsys.readouterr().out
    assert _taskset_calls(r) == []


def test_up_without_numa_prints_no_placement(lab, capsys):
    assert cli.main(["up", "-f", str(FIXTURE)], runner=FakeRunner()) == 0
    assert "numa node" not in capsys.readouterr().out


def test_up_gate_stops_before_tofu_on_wrong_storage(lab, capsys):
    storages = [s for s in EXAMPLE_API["nodes/pve/storage"] if s["storage"] != "local-lvm"]
    lab["api"]({**EXAMPLE_API, "nodes/pve/storage": storages})
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 2
    assert "tofu" not in r.argv0s()
    err = capsys.readouterr().err
    assert "check failed: storage local-lvm not found on pve" in err
    assert "providers.proxmox.storage" in err


def test_up_kvm_gate_passes_and_runs_tofu(lab):
    r = FakeRunner(stdout={"ssh": kvm_host()})
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "kvm"], runner=r) == 0
    assert lab["api"].calls == []
    commands = [remote_command(a) for a, _, _ in r.gate_probes()]
    assert commands[:2] == ["true", "virsh --connect qemu:///system version"]
    assert "virsh --connect qemu:///system vol-list default" in commands
    order = [a[0] for a, _, _ in r.calls]
    assert order.index("tofu") > len(r.gate_probes()) - 1
    assert r.argv0s() == ["tofu", "tofu", "ansible-playbook"]
    for _, env, _ in r.gate_probes():
        assert env is not None and "PROXMOX_VE_API_TOKEN" not in env


def test_up_kvm_gate_stops_before_tofu_on_missing_image(lab, capsys):
    r = FakeRunner(stdout={"ssh": kvm_host({"vol-list": " Name  Path\n----\n"})})
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "kvm"], runner=r) == 2
    assert r.argv0s() == []
    err = capsys.readouterr().err
    assert "check failed: base image not in pool default, run olab prepare --provider kvm" in err
    assert "providers.kvm.storage_pool" in err


def test_up_gate_ssh_env_has_no_token(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0
    probes = r.gate_probes()
    assert len(probes) == 2
    for _, env, _ in probes:
        assert env is not None and "PROXMOX_VE_API_TOKEN" not in env
        assert TOKEN not in json.dumps(env)


def _measurement_spec(tmp_path):
    spec = yaml.safe_load(FIXTURE.read_text())
    spec["measurement"] = True
    spec["name"] = "measured"
    path = tmp_path / "measured.yml"
    path.write_text(yaml.safe_dump(spec))
    return path


def test_up_of_a_measurement_lab_runs_the_checks_that_lab_needs(lab, capsys):
    # The example proxmox provider has no `numa`, so the gate refuses before tofu.
    assert cli.main(["up", "-f", str(_measurement_spec(lab["tmp"]))], runner=FakeRunner()) == 2
    err = capsys.readouterr().err
    assert "providers.proxmox.numa" in err


def test_up_of_an_ordinary_lab_runs_no_measurement_check(lab):
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 0


def test_a_half_deployed_measurement_lab_is_not_told_to_re_run(lab, capsys):
    """`olab up` refuses a second run on a measurement lab, so the hint must not suggest it."""
    _numa_lab(lab)
    r = FakeRunner(fail_on="tofu")
    assert cli.main(["up", "-f", str(_measurement_spec(lab["tmp"]))], runner=r) == 1
    err = capsys.readouterr().err
    assert "partially created" in err
    assert "re-run `olab up`" not in err
    assert "olab down measured" in err


def test_an_ordinary_half_deployed_lab_is_still_told_to_re_run(lab, capsys):
    r = FakeRunner(fail_on="tofu")
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 1
    assert "re-run `olab up`" in capsys.readouterr().err


def test_up_of_a_measurement_lab_that_can_be_held_still_works(lab, capsys):
    _numa_lab(lab)
    r = FakeRunner()
    assert cli.main(["up", "-f", str(_measurement_spec(lab["tmp"]))], runner=r) == 0
    assert "measurement: held still" in capsys.readouterr().out
    alloc = json.loads(next(lab["state"].rglob("allocation.json")).read_text())
    assert alloc["measurement"] is True
    endpoints = json.loads(next(lab["state"].rglob("endpoints.json")).read_text())
    assert endpoints["measurement"] is True


def test_a_second_up_on_that_lab_is_refused(lab, capsys):
    _numa_lab(lab)
    path = _measurement_spec(lab["tmp"])
    assert cli.main(["up", "-f", str(path)], runner=FakeRunner()) == 0
    capsys.readouterr()
    assert cli.main(["up", "-f", str(path)], runner=FakeRunner()) == 2
    assert "is a measurement and has state from an earlier `olab up`" in capsys.readouterr().err


def test_up_compose_memory_short_allocates_nothing(lab, capsys):
    lab["cfg_path"].write_text(yaml.safe_dump({"providers": {"compose": {}}}))
    r = FakeRunner(stdout={"docker": fake_engine(mem=1024**3)})
    assert cli.main(["up", "-f", str(FIXTURE), "--provider", "compose"], runner=r) == 2
    assert "providers.compose.memory" in capsys.readouterr().err
    assert not list(lab["state"].rglob("allocation.json"))


def test_up_compose_without_avx2_allocates_nothing(lab, capsys):
    compose_lab(lab)
    r = FakeRunner(stdout={"docker": fake_engine(run_error=GLIBC_ERROR)})
    assert cli.main(["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"], runner=r) == 2
    err = capsys.readouterr().err
    assert "providers.compose.cpu" in err
    assert "AVX2 (x86-64-v3)" in err
    assert not list(lab["state"].rglob("allocation.json"))


def _compose_dep(lab):
    return lab["state"] / "deployments" / "compose-core-single"


def test_up_compose_runs_compose(lab):
    compose_lab(lab)
    r = engine_runner()
    assert cli.main(["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"], runner=r) == 0
    project = _compose_dep(lab) / "compose"
    assert compose_calls(r) == [
        [
            "docker", "compose", "--project-directory", str(project),
            "up", "-d", "--wait", "--remove-orphans",
        ]
    ]  # fmt: skip
    assert {a[0] for a, _, _ in r.calls} == {"docker"}
    assert (project / "compose.yml").is_file()
    assert (project / ".env").stat().st_mode & 0o777 == 0o600
    assert (_compose_dep(lab) / "endpoints.json").is_file()


def test_up_compose_keeps_provider_secrets_from_compose(lab):
    """Compose runs without the token of the proxmox provider in the same config."""
    compose_beside_proxmox(lab)
    r = engine_runner()
    assert cli.main(["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"], runner=r) == 0
    [env] = compose_envs(r)
    assert env is not None and "PATH" in env
    assert "PROXMOX_VE_API_TOKEN" not in env


def test_up_compose_twice_reuses_allocation(lab):
    compose_lab(lab)
    args = ["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"]
    assert cli.main(args, runner=engine_runner()) == 0
    first = json.loads((_compose_dep(lab) / "allocation.json").read_text())
    r = engine_runner()
    assert cli.main(args, runner=r) == 0
    second = json.loads((_compose_dep(lab) / "allocation.json").read_text())
    assert second["port_base"] == first["port_base"]
    assert second["networks"] == first["networks"]
    assert any("up" in a for a in compose_calls(r))


def test_up_compose_refuses_gateway_spec(lab, capsys):
    compose_lab(lab)
    r = engine_runner()
    spec = ROOT / "catalog" / "core-kafka-gateway.yml"
    assert cli.main(["up", "-f", str(spec), "--provider", "compose"], runner=r) == 2
    assert r.calls == []
    assert "components.gw.kind" in capsys.readouterr().err
    assert not list(lab["state"].rglob("allocation.json"))


def test_up_compose_bad_database_version_allocates_nothing(lab, tmp_path, capsys):
    compose_lab(lab)
    r = engine_runner()
    data = yaml.safe_load(COMPOSE_FIXTURE.read_text())
    data["components"]["database"]["version"] = "latest"
    spec = tmp_path / "spec.yml"
    spec.write_text(yaml.safe_dump(data))
    assert cli.main(["up", "-f", str(spec), "--provider", "compose"], runner=r) == 2
    assert "components.database.version" in capsys.readouterr().err
    assert not list(lab["state"].rglob("allocation.json"))


def test_up_compose_route_without_target_allocates_nothing(lab, tmp_path, capsys):
    """A route via a component that routes no network needs `to`."""
    compose_lab(lab)
    data = yaml.safe_load((ROOT / "tests" / "fixtures" / "compose-minion-kafka.yml").read_text())
    data["components"]["minion"]["routes"] = [{"via": "kafka"}]
    spec = tmp_path / "spec.yml"
    spec.write_text(yaml.safe_dump(data))
    assert cli.main(["up", "-f", str(spec), "--provider", "compose"], runner=engine_runner()) == 2
    assert "components.minion.routes[0]: kafka has no routed network" in capsys.readouterr().err
    assert not list(lab["state"].rglob("allocation.json"))


def test_up_compose_compose_fails_keeps_deployment(lab, capsys):
    compose_lab(lab)
    r = engine_runner(compose_fails="up")
    assert cli.main(["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"], runner=r) == 1
    err = capsys.readouterr().err
    assert "partially created" in err and "olab down compose-core-single" in err
    assert (_compose_dep(lab) / "allocation.json").is_file()


def test_up_compose_avoids_engine_networks(lab):
    compose_lab(lab)
    r = engine_runner(networks={"other_db": ["198.18.0.0/24"], "other_sim": ["198.18.1.0/24"]})
    assert cli.main(["up", "-f", str(COMPOSE_FIXTURE), "--provider", "compose"], runner=r) == 0
    alloc = json.loads((_compose_dep(lab) / "allocation.json").read_text())
    assert {n["cidr"] for n in alloc["networks"].values()} == {"198.18.2.0/24", "198.18.3.0/24"}


def test_up_refuses_a_kind_the_provider_does_not_run(lab, monkeypatch, capsys):
    """Before tofu or a check of the hypervisor, with the kind's field and the kinds that run."""
    nl6 = replace(KINDS["nl6"], providers=frozenset({"compose"}))
    monkeypatch.setitem(KINDS, "nl6", nl6)
    r = FakeRunner()
    assert cli.main(["up", "-f", str(FIXTURE)], runner=r) == 2
    assert r.calls == []
    err = capsys.readouterr().err
    assert "components.nl6.kind" in err
    assert "'nl6' is not available on the proxmox provider" in err and "'monitoring'" in err
