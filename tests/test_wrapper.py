# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import os
import pwd
import re
import subprocess
from pathlib import Path

import olab

WRAPPER = Path(__file__).parent.parent / "bin" / "olab"


def test_wrapper_default_matches_package_version():
    m = re.search(r"^DEFAULT_VERSION=(\S+)$", WRAPPER.read_text(), re.MULTILINE)
    assert m, "bin/olab has no DEFAULT_VERSION"
    assert m.group(1) == olab.__version__


def _run_wrapper(tmp_path, *args, docker_info="", fake_uid=None, ssh_dir=True):
    """Run bin/olab with a fake docker that prints its run arguments, one per line."""
    home = tmp_path / "home"
    (home / ".config" / "olab").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "olab" / "config.yml").write_text("ssh_private_key: ~/.ssh/k\n")
    (home / ".local" / "share" / "olab").mkdir(parents=True, exist_ok=True)
    if ssh_dir:
        (home / ".ssh").mkdir(exist_ok=True)
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    docker = (
        "#!/bin/sh\n"
        f'case "$1" in info) echo "{docker_info}" ;; --version) echo "Docker 29" ;;\n'
        '  *) printf "%s\\n" "$@" ;;\nesac\n'
    )
    (fake / "docker").write_text(docker)
    (fake / "docker").chmod(0o755)
    if fake_uid is not None:
        (fake / "id").write_text(
            f'#!/bin/sh\n[ "$1" = -u ] && echo {fake_uid} || /usr/bin/id "$@"\n'
        )
        (fake / "id").chmod(0o755)
    env = {**os.environ, "HOME": str(home), "PATH": f"{fake}:{os.environ['PATH']}"}
    env.pop("OLAB_VERSION", None)
    out = subprocess.run(
        ["sh", str(WRAPPER), *(args or ("--version",))],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    return home, out


def test_wrapper_runs_as_the_calling_user(tmp_path):
    home, out = _run_wrapper(tmp_path)
    args = out.stdout.splitlines()
    assert args[args.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    # The entrypoint names the passwd entry and USER after the host user (#68).
    assert f"OLAB_HOST_USER={pwd.getpwuid(os.getuid()).pw_name}" in args
    # HOME stays container-local (#44); the host paths are passed explicitly.
    assert not any(a.startswith("HOME=") for a in args)
    assert f"OLAB_HOST_HOME={home}" in args
    assert f"OLAB_CONFIG={home}/.config/olab/config.yml" in args
    assert f"OLAB_STATE_DIR={home}/.local/share/olab" in args


def test_rootless_docker_keeps_container_root(tmp_path):
    _, out = _run_wrapper(tmp_path, docker_info="[name=seccomp,profile=builtin name=rootless]")
    assert "--user" not in out.stdout.splitlines()


def test_state_owned_by_another_user_stops_with_the_chown_hint(tmp_path):
    _, out = _run_wrapper(tmp_path, fake_uid=os.getuid() + 4242)
    assert out.returncode == 1
    assert "sudo chown -R" in out.stderr


def _publish(out):
    args = out.stdout.splitlines()
    return [args[i + 1] for i, a in enumerate(args) if a == "-p"]


def test_web_publishes_its_port_on_localhost(tmp_path):
    _, out = _run_wrapper(tmp_path, "web")
    assert _publish(out) == ["127.0.0.1:8480:8480"]
    assert "OLAB_WEB_BIND=0.0.0.0" in out.stdout.splitlines()


def test_web_port_flag(tmp_path):
    _, out = _run_wrapper(tmp_path, "web", "lab", "--port", "9000")
    assert _publish(out) == ["127.0.0.1:9000:9000"]
    _, out = _run_wrapper(tmp_path, "web", "--port=9001")
    assert _publish(out) == ["127.0.0.1:9001:9001"]


def test_other_commands_publish_no_port(tmp_path):
    _, out = _run_wrapper(tmp_path, "show")
    assert _publish(out) == []
    assert "OLAB_WEB_BIND=0.0.0.0" not in out.stdout.splitlines()


def test_web_mounts_config_writable_and_ssh_dir(tmp_path):
    home, out = _run_wrapper(tmp_path, "web")
    lines = out.stdout.splitlines()
    assert f"{home}/.config/olab:{home}/.config/olab" in lines
    assert f"{home}/.config/olab:{home}/.config/olab:ro" not in lines
    assert f"{home}/.ssh:{home}/.ssh:ro" in lines
    assert "PROXMOX_VE_API_TOKEN" in lines


def test_web_without_ssh_dir_still_starts(tmp_path):
    _, out = _run_wrapper(tmp_path, "web", ssh_dir=False)
    assert out.returncode == 0
    assert not [x for x in out.stdout.splitlines() if x.endswith("/.ssh:ro")]


def test_other_commands_keep_readonly_config(tmp_path):
    home, out = _run_wrapper(tmp_path, "show")
    lines = out.stdout.splitlines()
    assert f"{home}/.config/olab:{home}/.config/olab:ro" in lines
    assert f"{home}/.ssh:{home}/.ssh:ro" not in lines
    assert "PROXMOX_VE_API_TOKEN" not in lines
    assert "VSPHERE_PASSWORD" not in lines


def test_web_forwards_the_vsphere_password_variable(tmp_path):
    _, out = _run_wrapper(tmp_path, "web")
    args = out.stdout.splitlines()
    # Only the name: docker reads the value from the caller's environment.
    assert args[args.index("VSPHERE_PASSWORD") - 1] == "-e"
    assert not [a for a in args if a.startswith("VSPHERE_PASSWORD=")]


def test_release_build_ships_the_wrapper():
    # The release pipelines upload every file in dist/, so the copy is all it takes.
    makefile = (Path(__file__).parent.parent / "Makefile").read_text()
    assert "\t@install -m 0755 bin/olab dist/olab\n" in makefile
