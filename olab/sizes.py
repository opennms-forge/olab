# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Size classes, copied from opennms-benchmark terraform/proxmox/main.tf size_map.

Appended, never reordered: a deployment's class must keep meaning what it did.
"""

# name -> (memory_mib, vcpu)
SIZES: dict[str, tuple[int, int]] = {
    "tiny": (2048, 2),
    "small": (4096, 2),
    "medium": (8192, 2),
    "large": (8192, 4),
    "xlarge": (16384, 4),
    # CPU-heavy tiers at xlarge's memory.
    "xxlarge": (16384, 8),
    "xxxlarge": (16384, 16),
    # Memory tiers for GC pressure and RAM-sized caches.
    "xxlarge-mem": (32768, 8),
    "xxxlarge-mem": (32768, 16),
    "xxxlarge-mem48": (49152, 16),
}
