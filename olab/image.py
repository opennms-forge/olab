# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""The pinned base OS image every node boots from."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Image:
    url: str
    sha256: str
    name: str


# Ubuntu 26.04 LTS, pinned by dated release path and SHA256, never a `current` alias.
BASE_IMAGE = Image(
    url=(
        "https://cloud-images.ubuntu.com/releases/resolute/release-20260927/"
        "ubuntu-26.04-server-cloudimg-amd64.img"
    ),
    sha256="8800651811af9a85465ad1d552add729947bb16488dddb4a9b5305a3d97332b2",
    name="olab-ubuntu-26.04-20260927",
)
