# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check-identifiers.py"


def run(tmp_path, content, denylist=None):
    f = tmp_path / "sample.txt"
    f.write_text(content)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    if denylist is not None:
        d = tmp_path / "denylist"
        d.write_text(denylist)
        env["OLAB_DENYLIST"] = str(d)
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(f)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_allows_documentation_ranges(tmp_path):
    r = run(tmp_path, "192.0.2.5\n198.18.3.10\n10.42.0.1\n")
    assert r.returncode == 0, r.stdout + r.stderr


def test_allows_loopback_and_unspecified(tmp_path):
    r = run(tmp_path, "-p 127.0.0.1:8480:8480\nOLAB_WEB_BIND=0.0.0.0\n")
    assert r.returncode == 0, r.stdout + r.stderr


def test_allows_link_local(tmp_path):
    r = run(tmp_path, "inet 169.254.1.1/16 scope link\n")
    assert r.returncode == 0, r.stdout + r.stderr


def test_flags_private_address(tmp_path):
    # Built from parts so this file itself passes the guard.
    bad = ".".join(["172", "16", "8", "9"])
    r = run(tmp_path, f"host {bad} here\n")
    assert r.returncode == 1
    assert bad in r.stdout
    assert "sample.txt:1:" in r.stdout
    # A dash or a range before the address is not a version context.
    for text in (f"host-{bad}\n", f"range: 203.0.113.1-{bad}\n"):
        assert run(tmp_path, text).returncode == 1, text


def test_denylist_pattern(tmp_path):
    r = run(tmp_path, "ssh host.example-lab.net\n", denylist="example-lab\\.net\n")
    assert r.returncode == 1
    assert "sample.txt:1: denylisted hostname" in r.stdout
    assert "example-lab" not in r.stdout


def test_missing_denylist_is_ignored(tmp_path):
    r = run(tmp_path, "ssh host.example.net\n")
    assert r.returncode == 0


def test_allows_four_part_package_versions(tmp_path):
    bad = ".".join(["9", "1", "1", "0"])
    lock = f'version = "{bad}"\npyvmomi=={bad}\nurl = "https://x/pyvmomi-{bad}-py3-none-any.whl"\n'
    r = run(tmp_path, lock)
    assert r.returncode == 0, r.stdout + r.stderr
    for text in (f"host {bad} here\n", f"host-{bad}\n", f"range: 203.0.113.1-{bad}\n"):
        assert run(tmp_path, text).returncode == 1, text


def test_allows_netmasks(tmp_path):
    mask = ".".join(["255", "255", "255", "0"])
    r = run(tmp_path, f"<ip address='198.51.100.1' netmask='{mask}'/>\nmask {mask}\n")
    assert r.returncode == 0, r.stdout + r.stderr
    private = ".".join(["192", "168", "1", "1"])
    # Only the 255 prefix marks a netmask; a private address after netmask= is still flagged.
    assert run(tmp_path, f'netmask="{private}"\n').returncode == 1
    assert run(tmp_path, f"host {private} here\n").returncode == 1
