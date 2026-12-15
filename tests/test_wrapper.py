# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import os
import pwd
import re
import socket
import subprocess
from pathlib import Path

import pytest

import olab

WRAPPER = Path(__file__).parent.parent / "bin" / "olab"


def test_wrapper_default_matches_package_version():
    m = re.search(r"^DEFAULT_VERSION=(\S+)$", WRAPPER.read_text(), re.MULTILINE)
    assert m, "bin/olab has no DEFAULT_VERSION"
    assert m.group(1) == olab.__version__


def _run_wrapper(
    tmp_path,
    *args,
    docker_info="",
    fake_uid=None,
    ssh_dir=True,
    config="ssh_private_key: ~/.ssh/k\n",
    system="Darwin",
    extra_env=None,
):
    """Run bin/olab with a fake docker that prints its run arguments, one per line.

    uname reports `system`, and stat reports gid 4242 for any file."""
    home = tmp_path / "home"
    (home / ".config" / "olab").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "olab" / "config.yml").write_text(config)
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
    (fake / "uname").write_text(f"#!/bin/sh\necho {system}\n")
    (fake / "stat").write_text('#!/bin/sh\n[ "$1 $2 $3" = "-L -c %g" ] && echo 4242\n')
    for tool in ("uname", "stat"):
        (fake / tool).chmod(0o755)
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{fake}:{os.environ['PATH']}",
    }
    env.pop("OLAB_VERSION", None)
    env.pop("DOCKER_HOST", None)
    env.update(extra_env or {})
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


COMPOSE_CONFIG = "ssh_private_key: ~/.ssh/k\nproviders:\n  kvm:\n    host: kvm1\n  compose: {}\n"


def _socket_mounts(out):
    args = out.stdout.splitlines()
    return [args[i + 1] for i, a in enumerate(args) if a == "-v" and "docker.sock" in args[i + 1]]


@pytest.mark.parametrize(
    "config",
    [
        COMPOSE_CONFIG,
        "providers: {compose: {}}\n",
        "providers: {kvm: {host: kvm1}, compose: {}}\n",
    ],
    ids=["block", "flow", "flow-second"],
)
def test_mounts_socket_for_compose_provider(tmp_path, config):
    _, out = _run_wrapper(tmp_path, "up", config=config)
    assert _socket_mounts(out) == ["/var/run/docker.sock:/var/run/docker.sock"]


@pytest.mark.parametrize(
    "config",
    [
        "providers:\n  kvm:\n    host: kvm1\ncompose:\n  unrelated: 1\n",
        "providers: {kvm: {host: kvm1}}\ncompose: {unrelated: 1}\n",
        # The providers block ends at the next top-level key.
        "providers:\n  kvm:\n    host: kvm1\nnotes:\n  compose: {}\n",
    ],
    ids=["block", "flow", "under-later-key"],
)
def test_no_socket_without_compose_provider(tmp_path, config):
    _, out = _run_wrapper(tmp_path, "up", config=config)
    assert _socket_mounts(out) == []
    assert "--group-add" not in out.stdout.splitlines()


def test_web_gets_no_socket(tmp_path):
    # No web path runs docker, and the socket is root on the host.
    _, out = _run_wrapper(tmp_path, "web", config=COMPOSE_CONFIG)
    assert _socket_mounts(out) == []
    assert "--group-add" not in out.stdout.splitlines()
    _, out = _run_wrapper(tmp_path, "up", config=COMPOSE_CONFIG)
    assert _socket_mounts(out) == ["/var/run/docker.sock:/var/run/docker.sock"]


def test_docker_host_socket_is_mounted_at_the_default_path_on_linux(tmp_path, monkeypatch):
    env = _unix_socket(tmp_path, monkeypatch)
    _, out = _run_wrapper(tmp_path, "up", config=COMPOSE_CONFIG, system="Linux", extra_env=env)
    assert _socket_mounts(out) == [f"{tmp_path}/docker.sock:/var/run/docker.sock"]


def test_macos_mounts_the_engine_socket_whatever_docker_host_says(tmp_path):
    """On macOS the engine resolves the mount source inside its VM, where every engine
    serves /var/run/docker.sock and a forwarded host socket such as Colima's is absent."""
    env = {"DOCKER_HOST": f"unix://{tmp_path}/.colima/default/docker.sock"}
    _, out = _run_wrapper(tmp_path, "up", config=COMPOSE_CONFIG, system="Darwin", extra_env=env)
    assert _socket_mounts(out) == ["/var/run/docker.sock:/var/run/docker.sock"]


def _unix_socket(tmp_path, monkeypatch):
    """A unix socket file in tmp_path, as a DOCKER_HOST environment."""
    # Bind by a relative name: tmp_path can exceed the length limit of a socket path.
    # The file stays after the socket closes.
    monkeypatch.chdir(tmp_path)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind("docker.sock")
    return {"DOCKER_HOST": f"unix://{tmp_path / 'docker.sock'}"}


def test_socket_group_added_on_linux(tmp_path, monkeypatch):
    env = _unix_socket(tmp_path, monkeypatch)
    _, out = _run_wrapper(tmp_path, "up", config=COMPOSE_CONFIG, system="Linux", extra_env=env)
    args = out.stdout.splitlines()
    assert args[args.index("--group-add") + 1] == "4242"


def test_missing_socket_on_linux_names_the_path(tmp_path):
    env = {"DOCKER_HOST": f"unix://{tmp_path}/missing.sock"}
    _, out = _run_wrapper(tmp_path, "up", config=COMPOSE_CONFIG, system="Linux", extra_env=env)
    assert out.returncode == 1
    assert out.stderr == (
        f"olab: no Docker socket at {tmp_path}/missing.sock, "
        f"start the container engine or set DOCKER_HOST=unix://<path>\n"
    )


def test_socket_group_is_root_on_macos(tmp_path):
    # The engine runs in a VM, where the socket belongs to root, whatever the host file shows.
    _, out = _run_wrapper(tmp_path, "up", config=COMPOSE_CONFIG, system="Darwin")
    args = out.stdout.splitlines()
    assert args[args.index("--group-add") + 1] == "0"


def test_rootless_docker_adds_no_socket_group(tmp_path):
    info = "[name=seccomp,profile=builtin name=rootless]"
    _, out = _run_wrapper(tmp_path, "up", config=COMPOSE_CONFIG, docker_info=info)
    assert _socket_mounts(out) == ["/var/run/docker.sock:/var/run/docker.sock"]
    assert "--group-add" not in out.stdout.splitlines()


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
