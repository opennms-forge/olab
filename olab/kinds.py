# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Component kinds and the internal network segments a spec may use."""

from __future__ import annotations

from dataclasses import dataclass, field

# Internal network segments, each named after the traffic it carries.
# website/docs/reference/lab-specs/ lists them and olab/schema/spec-v1.json enforces them.
SEGMENTS: tuple[str, ...] = ("db", "msgbus", "sim", "es", "metrics")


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
    max_count: int | None = None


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
        # ansible-opennms v0.16.0 serves the web UI over HTTPS on 8443 with a self-signed
        # certificate, and keeps plain 8980 on the Core's loopback.
        ports={"web": 8443},
        default_disk_gb=40,
    ),
    "opennms-minion": Kind(
        name="opennms-minion",
        group="minion",
        role="indigo423.opennms.opennms_minion",
        version_var="opennms_version",
        default_disk_gb=20,
    ),
    "opennms-sentinel": Kind(
        name="opennms-sentinel",
        group="sentinel",
        role="indigo423.opennms.opennms_sentinel",
        version_var="opennms_version",
        default_disk_gb=20,
    ),
    "kafka": Kind(
        name="kafka",
        group="message_broker",
        role="indigo423.opennms.stub_kafka",
        version_var="kafka_version",
        ports={"broker": 9092},
        default_disk_gb=50,
        max_count=1,
    ),
    "elasticsearch": Kind(
        name="elasticsearch",
        group="elasticsearch",
        role="indigo423.opennms.stub_elasticsearch",
        version_var="es_version",
        ports={"http": 9200},
        default_disk_gb=50,
        max_count=1,
    ),
    "mimir": Kind(
        name="mimir",
        group="mimir",
        role="indigo423.opennms.stub_mimir",
        version_var="mimir_version",
        ports={"http": 8080},
        default_disk_gb=50,
        max_count=1,
    ),
    "victoriametrics": Kind(
        name="victoriametrics",
        group="victoriametrics",
        role="indigo423.opennms.stub_victoriametrics",
        version_var="victoriametrics_version",
        ports={"http": 8428},
        default_disk_gb=50,
        max_count=1,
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
    "monitoring": Kind(
        name="monitoring",
        group="monitoring",
        role="olab_monitoring",
        version_var="olab_monitoring_version",
        ports={"https": 443},
        default_disk_gb=30,
        max_count=1,
    ),
    "gateway": Kind(
        name="gateway",
        group="gateway",
        role="olab_gateway",
        version_var="olab_gateway_version",
        ports={"https": 443},
        default_disk_gb=10,
        max_count=1,
    ),
}
