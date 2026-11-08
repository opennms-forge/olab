#!/usr/bin/env python3
# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Fail on lab identifiers: IPv4 outside the allowed ranges and denylisted hostnames.

Usage: check-identifiers.py [PATH...]
With no PATH, scans every git-tracked file.
$OLAB_DENYLIST (default ~/.config/olab/denylist) holds one regex per line.
The denylist is ignored when the file is absent.
A netmask is not an address: a dotted quad starting with 255 is skipped.
"""

import ipaddress
import os
import re
import subprocess
import sys
from pathlib import Path

ALLOWED = [
    ipaddress.ip_network(n)
    for n in (
        "192.0.2.0/24",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "198.18.0.0/15",
        "10.42.0.0/16",
        # Link-local addresses name no lab: a guest picks one when DHCP gives it nothing.
        "169.254.0.0/16",
        # Loopback and the unspecified address name no lab: `olab web` binds them.
        "127.0.0.0/8",
        "0.0.0.0/32",
    )
]
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)")
# A four-part package version, such as pyvmomi's in uv.lock, is not an address: it follows
# `version = "` or `==`, or sits in a wheel or sdist file name.
VERSION_BEFORE = re.compile(r'(?:version\s*=\s*"|==)$')
VERSION_AFTER = re.compile(r"(?:-py\d|-cp\d|\.tar\.|\.whl|\.zip)")


def load_denylist() -> list[re.Pattern]:
    path = Path(os.environ.get("OLAB_DENYLIST") or "~/.config/olab/denylist").expanduser()
    if not path.is_file():
        return []
    patterns = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            patterns.append(re.compile(line, re.IGNORECASE))
    return patterns


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout.decode()
    return [p for p in out.split("\0") if p]


def scan(path: str, denylist: list[re.Pattern]) -> list[str]:
    p = Path(path)
    if not p.is_file():
        return []
    data = p.read_bytes()
    if b"\0" in data:
        return []
    findings = []
    for no, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
        for m in IPV4.finditer(line):
            if VERSION_BEFORE.search(line[: m.start()]) or VERSION_AFTER.match(line[m.end() :]):
                continue
            # A netmask, such as libvirt's `<ip netmask='...'>`, names no lab.
            if m.group().startswith("255."):
                continue
            try:
                addr = ipaddress.ip_address(m.group())
            except ValueError:
                continue
            if not any(addr in net for net in ALLOWED):
                findings.append(f"{path}:{no}: IPv4 {addr} outside allowed ranges")
        for pat in denylist:
            if pat.search(line):
                findings.append(f"{path}:{no}: denylisted hostname")
    return findings


def main(argv: list[str]) -> int:
    files = argv or tracked_files()
    denylist = load_denylist()
    findings = [f for path in files for f in scan(path, denylist)]
    for f in findings:
        print(f)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
