# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import copy
import re
from pathlib import Path

import pytest
import yaml

from olab import setup
from olab.allocate import AllocationError
from olab.config import ConfigError, load_config
from olab.run import RunError
from olab.setup import rehearse
from tests.helpers import EXAMPLE, TOKEN, FakeRunner, kvm_host

STAMP = re.compile(r"config\.yml\.\d{8}T\d{6}")


def _example() -> dict:
    return yaml.safe_load(EXAMPLE.read_text())


def _write(path, data: dict) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def test_config_file_honours_olab_config(monkeypatch, tmp_path):
    monkeypatch.setenv("OLAB_CONFIG", str(tmp_path / "c.yml"))
    assert setup.config_file() == tmp_path / "c.yml"
    monkeypatch.delenv("OLAB_CONFIG")
    assert setup.config_file().name == "config.yml"
    assert "~" not in str(setup.config_file())


def test_current_missing_file(tmp_path):
    state = setup.current(tmp_path / "config.yml")
    assert state == {"exists": False, "raw": {}, "error": None, "providers": []}


def test_current_valid_file(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text(EXAMPLE.read_text())
    state = setup.current(path)
    assert state["exists"] is True
    assert state["error"] is None
    assert state["raw"] == _example()
    assert state["providers"] == ["proxmox", "kvm", "vmware"]


def test_current_with_config_error_reports_path(tmp_path):
    data = _example()
    data["providers"]["proxmox"]["mgmt"]["gateway"] = "198.51.100.1"
    path = tmp_path / "config.yml"
    _write(path, data)
    state = setup.current(path)
    assert state["exists"] is True
    assert state["raw"] == data
    assert state["providers"] == ["proxmox", "kvm", "vmware"]
    assert state["error"]["path"] == "providers.proxmox.mgmt.gateway"
    assert "outside 192.0.2.0/24" in state["error"]["message"]


def test_current_with_invalid_yaml(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("providers: [unclosed\n")
    state = setup.current(path)
    assert state["exists"] is True
    assert state["raw"] == {}
    assert state["providers"] == []
    assert state["error"]["path"] == ""
    assert "is not valid YAML" in state["error"]["message"]


def test_merge_keeps_other_providers_numa_outside_and_template():
    old = _example()
    old["providers"]["proxmox"]["numa"] = [{"cpus": "0-3", "memory_gib": 32}]
    old["providers"]["proxmox"]["outside"] = {"bridge": "vmbr2", "vlan": 20}
    before = copy.deepcopy(old)
    proxmox = copy.deepcopy(old["providers"]["proxmox"])
    for key in ("numa", "outside", "template_vm_id"):
        del proxmox[key]
    proxmox["node"] = "pve2"
    top = {"default_provider": "kvm", "api_token": "s3cret-value"}

    new = setup.merge(old, "proxmox", proxmox, top)

    assert old == before
    assert "numa" not in proxmox
    pve = new["providers"]["proxmox"]
    assert pve["node"] == "pve2"
    assert pve["numa"] == [{"cpus": "0-3", "memory_gib": 32}]
    assert pve["outside"] == {"bridge": "vmbr2", "vlan": 20}
    assert pve["template_vm_id"] == 9100
    assert new["providers"]["kvm"] == old["providers"]["kvm"]
    assert new["providers"]["vmware"] == old["providers"]["vmware"]
    assert new["default_provider"] == "kvm"
    assert new["ssh_public_key"] == old["ssh_public_key"]
    assert "api_token" not in new


def test_merge_new_values_win_over_old():
    old = _example()
    proxmox = copy.deepcopy(old["providers"]["proxmox"])
    proxmox["template_vm_id"] = 9200
    top = {"ssh_public_key": "~/.ssh/lab.pub", "ssh_private_key": "~/.ssh/lab"}
    new = setup.merge(old, "proxmox", proxmox, top)
    assert new["providers"]["proxmox"]["template_vm_id"] == 9200
    assert new["ssh_public_key"] == "~/.ssh/lab.pub"
    assert new["ssh_private_key"] == "~/.ssh/lab"
    assert new["default_provider"] == "proxmox"


def test_merge_into_empty_config():
    proxmox = _example()["providers"]["proxmox"]
    new = setup.merge({}, "proxmox", proxmox, {"default_provider": "proxmox"})
    assert new == {"default_provider": "proxmox", "providers": {"proxmox": proxmox}}


def test_merge_keeps_the_other_provider():
    old = _example()
    numa = [{"cpus": "0-3", "memory_gib": 32}]
    old["providers"]["kvm"]["numa"] = numa
    kvm = copy.deepcopy(old["providers"]["kvm"])
    del kvm["numa"]
    kvm["storage_pool"] = "lab"

    new = setup.merge(old, "kvm", kvm, {"default_provider": "kvm"})

    assert new["providers"]["kvm"]["storage_pool"] == "lab"
    assert new["providers"]["kvm"]["numa"] == numa
    assert new["providers"]["proxmox"] == old["providers"]["proxmox"]
    assert new["providers"]["vmware"] == old["providers"]["vmware"]
    assert new["default_provider"] == "kvm"

    proxmox = copy.deepcopy(new["providers"]["proxmox"])
    proxmox["node"] = "pve2"
    back = setup.merge(new, "proxmox", proxmox, {"default_provider": "proxmox"})

    assert back["providers"]["proxmox"]["node"] == "pve2"
    assert back["providers"]["kvm"] == new["providers"]["kvm"]
    assert back["default_provider"] == "proxmox"


def test_merge_keeps_vmware_outside():
    old = _example()
    old["providers"]["vmware"]["outside"] = {"portgroup": "PG-LAB-OUT"}
    vmware = copy.deepcopy(old["providers"]["vmware"])
    del vmware["outside"]
    vmware["folder"] = "lab"

    new = setup.merge(old, "vmware", vmware, {"default_provider": "vmware"})

    assert new["providers"]["vmware"]["folder"] == "lab"
    assert new["providers"]["vmware"]["outside"] == {"portgroup": "PG-LAB-OUT"}
    assert new["providers"]["proxmox"] == old["providers"]["proxmox"]


def test_plan_save_diff_and_validation_error(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text(EXAMPLE.read_text())
    new = _example()
    new["providers"]["proxmox"]["node"] = "pve2"

    plan = setup.plan_save(path, new)
    assert plan["error"] is None
    assert plan["changed"] is True
    assert plan["diff"].startswith(f"--- {path}\n+++ {path}\n")
    assert "+    node: pve2\n" in plan["diff"]
    assert "-    node: pve\n" in plan["diff"]

    new["providers"]["proxmox"]["mgmt"]["gateway"] = "198.51.100.1"
    plan = setup.plan_save(path, new)
    assert plan["error"]["path"] == "providers.proxmox.mgmt.gateway"
    assert "outside 192.0.2.0/24" in plan["error"]["message"]


def test_plan_save_missing_file_diffs_against_empty(tmp_path):
    path = tmp_path / "config.yml"
    plan = setup.plan_save(path, _example())
    assert plan["error"] is None
    assert plan["changed"] is True
    added = [ln for ln in plan["diff"].splitlines() if ln.startswith("+") and ln != f"+++ {path}"]
    assert len(added) == len(setup.render(_example()).splitlines())


def test_plan_save_rejects_token_field(tmp_path):
    new = _example()
    new["providers"]["proxmox"]["api_token"] = "s3cret-value"
    plan = setup.plan_save(tmp_path / "config.yml", new)
    assert plan["error"] == {
        "path": "providers.proxmox.api_token",
        "message": "is not a known key",
    }


def test_save_writes_backup_and_mode_600(tmp_path):
    path = tmp_path / "config.yml"
    old_text = EXAMPLE.read_text()
    path.write_text(old_text)
    path.chmod(0o644)
    new = _example()
    new["providers"]["proxmox"]["node"] = "pve2"

    result = setup.save(path, new)

    assert result["written"] is True
    backup = tmp_path / result["backup"].rsplit("/", 1)[-1]
    assert result["backup"] == str(backup)
    assert STAMP.fullmatch(backup.name)
    assert backup.read_text() == old_text
    assert path.read_text() == setup.render(new)
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_config(path).provider("proxmox").node == "pve2"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(["config.yml", backup.name])


def test_saves_in_the_same_second_keep_every_backup(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "_stamp", lambda: "20261108T120000")
    path = tmp_path / "config.yml"
    path.write_text(EXAMPLE.read_text())
    texts = [path.read_text()]
    for node in ("pve2", "pve3", "pve4"):
        new = _example()
        new["providers"]["proxmox"]["node"] = node
        setup.save(path, new)
        texts.append(path.read_text())
    backups = [f"{path}.20261108T120000", f"{path}.20261108T120000-1", f"{path}.20261108T120000-2"]
    assert [Path(b).read_text() for b in backups] == texts[:3]


def test_save_new_file_creates_parent_without_backup(tmp_path):
    path = tmp_path / "olab" / "config.yml"
    result = setup.save(path, _example())
    assert result == {"written": True, "backup": None}
    assert path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["config.yml"]
    load_config(path)


def test_save_unchanged_writes_nothing(tmp_path):
    path = tmp_path / "config.yml"
    data = _example()
    path.write_text(setup.render(data))
    mtime = path.stat().st_mtime_ns

    result = setup.save(path, data)

    assert result == {"written": False, "backup": None}
    assert path.stat().st_mtime_ns == mtime
    assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]


def test_save_raises_on_invalid_config(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text(EXAMPLE.read_text())
    new = _example()
    del new["providers"]["proxmox"]["node"]
    with pytest.raises(ConfigError) as ei:
        setup.save(path, new)
    assert ei.value.path == "providers.proxmox.node"
    assert path.read_text() == EXAMPLE.read_text()
    assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]


def test_key_in_ssh_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("OLAB_HOST_HOME", str(tmp_path))
    assert setup.key_in_ssh_dir("~/.ssh/id_ed25519") is True
    assert setup.key_in_ssh_dir(str(tmp_path / ".ssh" / "lab" / "id")) is True
    assert setup.key_in_ssh_dir("~/keys/id_ed25519") is False
    assert setup.key_in_ssh_dir("/etc/ssh/id_ed25519") is False


def test_save_refuses_key_outside_ssh_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("OLAB_HOST_HOME", str(tmp_path / "home"))
    path = tmp_path / "config.yml"
    path.write_text(EXAMPLE.read_text())
    new = _example()
    new["ssh_private_key"] = str(tmp_path / "keys" / "id")

    plan = setup.plan_save(path, new)
    assert plan["error"] == {
        "path": "ssh_private_key",
        "message": "keep the key under ~/.ssh so the container can reach it",
    }
    with pytest.raises(ConfigError, match="keep the key under ~/.ssh"):
        setup.save(path, new)
    assert path.read_text() == EXAMPLE.read_text()


def test_render_round_trips_through_load_config(tmp_path):
    data = _example()
    path = tmp_path / "config.yml"
    path.write_text(setup.render(data))
    assert yaml.safe_load(path.read_text()) == data
    assert load_config(path) == load_config(EXAMPLE)
    assert setup.render(data).startswith("ssh_public_key:")


def test_rehearse_runs_init_and_plan_in_a_temp_dir(lab):
    class ReadsTfvars(FakeRunner):
        def run(self, argv, env=None, cwd=None, *, quiet=False, capture=False):
            tfvars = Path(argv[1].removeprefix("-chdir=")) / "olab.auto.tfvars.json"
            self.tfvars = tfvars.read_text()
            return super().run(argv, env, cwd, quiet=quiet, capture=capture)

    cfg = load_config()
    r = ReadsTfvars()
    result = rehearse(cfg, cfg.provider("proxmox"), TOKEN, r)
    calls = r.non_ssh()
    assert [c[0][2] for c in calls] == ["init", "plan"]
    # Unpacking fails unless init and plan ran in one directory.
    (workdir,) = {Path(c[0][1].removeprefix("-chdir=")) for c in calls}
    assert not workdir.parent.exists()
    assert all(c[1]["TF_VAR_proxmox_api_token"] == TOKEN for c in calls)
    assert result.status == "pass"
    assert result.message == "tofu plan succeeded for one VM"
    assert "olab-rehearse-probe" in r.tfvars
    assert TOKEN not in r.tfvars
    assert not (lab["state"] / "deployments" / "olab-rehearse").exists()


def test_rehearse_failure_carries_plan_output_without_token(lab):
    class PlanFails(FakeRunner):
        def run(self, argv, env=None, cwd=None, *, quiet=False, capture=False):
            super().run(argv, env, cwd, quiet=quiet, capture=capture)
            if argv[2] == "plan":
                raise RunError(argv, 1, output="x\n" * 30 + f"Error: bad token {TOKEN}\n")

    cfg = load_config()
    result = rehearse(cfg, cfg.provider("proxmox"), TOKEN, PlanFails())
    assert result.key == "providers.proxmox"
    assert result.status == "fail"
    assert result.message.startswith("tofu plan failed: ")
    assert TOKEN not in result.message
    assert "***" in result.message
    assert len(result.message.removeprefix("tofu plan failed: ").splitlines()) <= 20


def test_rehearse_allocation_error_is_a_fail_with_the_reason(lab, monkeypatch):
    def no_fit(spec, pcfg, state_root):
        raise AllocationError("no numa node fits probe")

    monkeypatch.setattr(setup, "allocate", no_fit)
    cfg = load_config()
    r = FakeRunner()
    result = rehearse(cfg, cfg.provider("proxmox"), TOKEN, r)
    assert (result.key, result.status, result.message) == (
        "providers.proxmox",
        "fail",
        "no numa node fits probe",
    )
    assert r.non_ssh() == []


def test_rehearse_missing_tofu_root_is_a_fail(lab, tmp_path, monkeypatch):
    monkeypatch.setenv("OLAB_HOME", str(tmp_path / "nowhere"))
    cfg = load_config()
    result = rehearse(cfg, cfg.provider("proxmox"), TOKEN, FakeRunner())
    assert result.status == "fail"
    assert result.message.startswith("no OpenTofu root at ")


def test_rehearse_kvm_uses_pool_dir_and_no_token(lab):
    class ReadsTfvars(FakeRunner):
        def run(self, argv, env=None, cwd=None, *, quiet=False, capture=False):
            if argv[0] == "tofu":
                tfvars = Path(argv[1].removeprefix("-chdir=")) / "olab.auto.tfvars.json"
                self.tfvars = tfvars.read_text()
            return super().run(argv, env, cwd, quiet=quiet, capture=capture)

    cfg = load_config()
    r = ReadsTfvars(stdout={"ssh": kvm_host()})
    result = rehearse(cfg, cfg.provider("kvm"), None, r)
    assert (result.key, result.status) == ("providers.kvm", "pass")
    assert any("pool-dumpxml" in c for c in r.ssh_commands())
    calls = r.non_ssh()
    assert [c[0][2] for c in calls] == ["init", "plan"]
    assert "/var/lib/libvirt/images/" in r.tfvars
    for _, env, _ in calls:
        assert "TF_VAR_proxmox_api_token" not in env
        assert TOKEN not in env.values()


def test_rehearse_kvm_pool_lookup_failure_is_a_fail(lab):
    cfg = load_config()
    r = FakeRunner(stdout={"ssh": kvm_host({"pool-dumpxml": ""})})
    result = rehearse(cfg, cfg.provider("kvm"), None, r)
    assert (result.key, result.status) == ("providers.kvm", "fail")
    assert "pool" in result.message
    assert r.non_ssh() == []


def test_rehearse_refuses_vsphere_and_proxmox_without_token(lab):
    cfg = load_config()
    vmware = rehearse(cfg, cfg.provider("vmware"), None, FakeRunner())
    assert (vmware.key, vmware.status, vmware.message) == (
        "providers.vmware",
        "fail",
        "paste the password first",
    )
    pve = rehearse(cfg, cfg.provider("proxmox"), None, FakeRunner())
    assert (pve.key, pve.status, pve.message) == (
        "providers.proxmox",
        "fail",
        "paste the token first",
    )


def test_rehearse_kvm_without_env_drops_the_default_token_variable(lab):
    kvm_only = {**lab["cfg"], "default_provider": "kvm"}
    kvm_only["providers"] = {"kvm": lab["cfg"]["providers"]["kvm"]}
    lab["cfg_path"].write_text(yaml.safe_dump(kvm_only))
    cfg = load_config()
    r = FakeRunner(stdout={"ssh": kvm_host()})
    result = rehearse(cfg, cfg.provider("kvm"), None, r)
    assert result.status == "pass"
    assert {c[0][0] for c in r.calls} == {"ssh", "tofu"}
    for _, env, _ in r.calls:
        assert "PROXMOX_VE_API_TOKEN" not in env
        assert TOKEN not in env.values()


def test_rehearse_vmware_masks_the_password(lab):
    class PlanFails(FakeRunner):
        def run(self, argv, env=None, cwd=None, *, quiet=False, capture=False):
            super().run(argv, env, cwd, quiet=quiet, capture=capture)
            if argv[2] == "plan":
                raise RunError(argv, 1, output=f"Error: login failed for {TOKEN}\n")

    cfg = load_config()
    r = PlanFails()
    result = rehearse(cfg, cfg.provider("vmware"), TOKEN, r)
    assert (result.key, result.status) == ("providers.vmware", "fail")
    assert TOKEN not in result.message and "***" in result.message
    for _, env, _ in r.non_ssh():
        assert env["TF_VAR_vsphere_password"] == TOKEN
        assert "VSPHERE_PASSWORD" not in env and "PROXMOX_VE_API_TOKEN" not in env
