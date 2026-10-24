# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import shlex
from pathlib import Path

from olab.sshargs import ssh_common_args

KEY = Path("/keys dir/id_ed25519")
KH = Path("/state dir/known_hosts")


def _proxy(args):
    token = [a for a in args if a.startswith("ProxyCommand=")]
    assert len(token) == 1
    return shlex.split(token[0].removeprefix("ProxyCommand="))


def test_outer_options():
    args = ssh_common_args("root@pve.example.net", KEY, KH)
    for opt in (
        "BatchMode=yes",
        "StrictHostKeyChecking=accept-new",
        f"UserKnownHostsFile={KH}",
        "IdentitiesOnly=yes",
    ):
        assert opt in args
    assert args[args.index("-i") + 1] == str(KEY)
    assert not any("ProxyJump" in a for a in args)


def test_proxy_command_carries_options():
    proxy = _proxy(ssh_common_args("root@pve.example.net", KEY, KH))
    assert proxy[0] == "ssh"
    assert f"UserKnownHostsFile={KH}" in proxy
    assert "StrictHostKeyChecking=accept-new" in proxy and "BatchMode=yes" in proxy
    assert proxy[proxy.index("-i") + 1] == str(KEY)
    assert proxy[-3:] == ["-W", "%h:%p", "root@pve.example.net"]
    assert "-p" not in proxy


def test_jump_host_port():
    proxy = _proxy(ssh_common_args("root@pve.example.net:2222", KEY, KH))
    assert proxy[proxy.index("-p") + 1] == "2222"
    assert proxy[-1] == "root@pve.example.net"


def test_join_round_trips():
    args = ssh_common_args("root@pve.example.net", KEY, KH)
    assert shlex.split(shlex.join(args)) == args


def test_keepalive_on_every_hop():
    # Long quiet tasks (OpenNMS restart, package downloads) dropped the connection (#64).
    from olab.sshargs import ssh_direct_args

    args = ssh_common_args("root@pve.example.net", KEY, KH)
    for hop in (args, _proxy(args), ssh_direct_args(KEY, KH)):
        assert "ServerAliveInterval=30" in hop
        assert "ServerAliveCountMax=6" in hop
