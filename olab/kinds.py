# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Component kinds: which Ansible group and role configure a VM."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Kind:
    name: str
    group: str
    role: str
    version_var: str
    ports: dict[str, int] = field(default_factory=dict)
    routed_cidr_var: str | None = None
    routed_cidr_default: str | None = None
    default_disk_gb: int = 20


KINDS: dict[str, Kind] = {
    "postgresql": Kind(
        name="postgresql",
        group="database",
        role="indigo423.opennms.stub_pgsql",
        version_var="pg_version",
        ports={"postgresql": 5432},
        default_disk_gb=20,
    ),
    "opennms-core": Kind(
        name="opennms-core",
        group="core",
        role="indigo423.opennms.opennms_core",
        version_var="opennms_version",
        ports={"web": 8980},
        default_disk_gb=40,
    ),
    "nl6": Kind(
        name="nl6",
        group="net_sim",
        role="labmonkeys.nl6.nl6",
        version_var="nl6_version",
        ports={"api": 8080},
        routed_cidr_var="nl6_sim_network",
        routed_cidr_default="10.42.0.0/16",
        default_disk_gb=20,
    ),
}
