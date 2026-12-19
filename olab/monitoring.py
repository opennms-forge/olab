# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Derive the monitoring VM's config and the profiling agent vars from a spec.

Prometheus scrapes and Pyroscope pushes run over mgmt addresses, as do the Traefik
back ends for OpenNMS and nl6. Kafbat and the PostgreSQL datasource use the address
on the segment the monitoring VM shares with its peer.
`olab.wiring` imports this module, so it must not import `olab.wiring`.
"""

from __future__ import annotations

from typing import Any

from olab.allocate import Allocation, Node
from olab.spec import Component, Spec, monitoring_component

PYROSCOPE_PORT = 4040
NODE_EXPORTER_PORT = 9100
# The JMX exporter port on every OpenNMS JVM, set through the ansible-opennms role variables.
JMX_PORT = 9299
# Component kind to its `app` label and role variable.
_JMX = {
    "opennms-core": ("core", "opennms_core_jmx_exporter_port"),
    "opennms-minion": ("minion", "opennms_minion_jmx_exporter_port"),
    "opennms-sentinel": ("sentinel", "opennms_sentinel_jmx_exporter_port"),
}
# Back ends on the monitoring VM itself, as Traefik's container reaches them.
_LOCAL = {
    "grafana": 3000,
    "prometheus": 9090,
    "pyroscope": PYROSCOPE_PORT,
    "kafka": 8080,
    "pgadmin": 5050,
}
# The opennms_core role does not manage the web admin account, so OpenNMS keeps its default.
OPENNMS_USER = "admin"
OPENNMS_PASSWORD = "admin"
# The opennms_core role defaults for the database it creates.
OPENNMS_DB_NAME = "opennms_horizon"
OPENNMS_DB_USER = "opennms"


def _nodes(alloc: Allocation, kind: str, spec: Spec) -> list[Node]:
    return [n for n in alloc.nodes if spec.components[n.component].kind.name == kind]


def _monitor_node(spec: Spec, alloc: Allocation) -> Node | None:
    mon = monitoring_component(spec)
    if mon is None:
        return None
    return next(n for n in alloc.nodes if n.component == mon.name)


def _peer_addr(spec: Spec, alloc: Allocation, role: str) -> str | None:
    """Address of the monitoring VM's peer for `role` on the segment they share."""
    mon = monitoring_component(spec)
    if mon is None or role not in mon.peers:
        return None
    name, net = mon.peers[role]
    return str(next(n for n in alloc.nodes if n.component == name).internal[net])


def _store(spec: Spec, alloc: Allocation) -> tuple[str, Node] | None:
    """The lab's metric store kind and its first VM, if it has one."""
    for kind in ("victoriametrics", "mimir"):
        nodes = _nodes(alloc, kind, spec)
        if nodes:
            return kind, nodes[0]
    return None


def _local(port: int) -> str:
    return f"http://host.docker.internal:{port}"


def prometheus_config(spec: Spec, alloc: Allocation) -> dict[str, Any]:
    mon = _monitor_node(spec, alloc)
    self_labels = {"instance": mon.hostname} if mon else {}
    jobs: list[dict[str, Any]] = [
        {
            "job_name": "node",
            "static_configs": [
                {"targets": [f"{n.mgmt}:{NODE_EXPORTER_PORT}"], "labels": {"instance": n.hostname}}
                for n in alloc.nodes
            ],
        },
        {
            "job_name": "prometheus",
            "metrics_path": "/prometheus/metrics",
            "static_configs": [{"targets": ["localhost:9090"], "labels": dict(self_labels)}],
        },
        {
            "job_name": "pyroscope",
            "static_configs": [
                {"targets": [f"localhost:{PYROSCOPE_PORT}"], "labels": dict(self_labels)}
            ],
        },
    ]
    jmx = [
        {
            "targets": [f"{n.mgmt}:{JMX_PORT}"],
            "labels": {"app": _JMX[kind][0], "instance": n.hostname},
        }
        for kind in _JMX
        for n in _nodes(alloc, kind, spec)
    ]
    if jmx:
        jobs.append({"job_name": "jmx", "static_configs": jmx})
    store = _store(spec, alloc)
    if store is not None:
        kind, node = store
        port = spec.components[node.component].kind.ports["http"]
        jobs.append(
            {
                "job_name": kind,
                "static_configs": [
                    {"targets": [f"{node.mgmt}:{port}"], "labels": {"instance": node.hostname}}
                ],
            }
        )
    return {"global": {"scrape_interval": "15s"}, "scrape_configs": jobs}


def _router(path_rule: str, service: str, middleware: str | None = None) -> dict[str, Any]:
    r: dict[str, Any] = {"rule": path_rule, "entryPoints": ["websecure"], "service": service}
    if middleware:
        r["middlewares"] = [middleware]
    r["tls"] = {}
    return r


def _service(url: str) -> dict[str, Any]:
    return {"loadBalancer": {"servers": [{"url": url}]}}


def _strip(prefix: str) -> dict[str, Any]:
    return {"stripPrefix": {"prefixes": [prefix]}}


def _opennms_route(
    spec: Spec, alloc: Allocation, routers: dict, services: dict, transports: dict
) -> None:
    cores = _nodes(alloc, "opennms-core", spec)
    if cores:
        port = spec.components[cores[0].component].kind.ports["web"]
        routers["opennms"] = _router("PathPrefix(`/opennms`)", "opennms")
        services["opennms"] = _service(f"https://{cores[0].mgmt}:{port}")
        # The Core's certificate is self-signed.
        services["opennms"]["loadBalancer"]["serversTransport"] = "opennms"
        transports["opennms"] = {"insecureSkipVerify": True}


def _nl6_route(
    spec: Spec, alloc: Allocation, routers: dict, middlewares: dict, services: dict
) -> None:
    sims = _nodes(alloc, "nl6", spec)
    if sims:
        port = spec.components[sims[0].component].kind.ports["api"]
        routers["opensim"] = _router("PathPrefix(`/nl6`)", "opensim", "opensim-strip")
        routers["opensim-assets"] = _router(
            "PathPrefix(`/web`) || PathPrefix(`/api`) || Path(`/logo.png`)", "opensim"
        )
        middlewares["opensim-strip"] = _strip("/nl6")
        services["opensim"] = _service(f"http://{sims[0].mgmt}:{port}")


def optional_apps(spec: Spec, alloc: Allocation) -> list[str]:
    """The kafka and pgadmin apps the monitoring VM serves, in route order."""
    return [
        name
        for name, role in (("kafka", "broker"), ("pgadmin", "database"))
        if _peer_addr(spec, alloc, role) is not None
    ]


def traefik_dynamic(spec: Spec, alloc: Allocation) -> dict[str, Any]:
    routers: dict[str, Any] = {
        "grafana": _router("PathPrefix(`/grafana`)", "grafana"),
        "prometheus": _router("PathPrefix(`/prometheus`)", "prometheus"),
        "pyroscope": _router("PathPrefix(`/pyroscope`)", "pyroscope", "pyroscope-strip"),
    }
    middlewares: dict[str, Any] = {"pyroscope-strip": _strip("/pyroscope")}
    services: dict[str, Any] = {
        name: _service(_local(_LOCAL[name])) for name in ("grafana", "prometheus", "pyroscope")
    }
    transports: dict[str, Any] = {}
    _opennms_route(spec, alloc, routers, services, transports)
    for name in optional_apps(spec, alloc):
        routers[name] = _router(f"PathPrefix(`/{name}`)", name)
        services[name] = _service(_local(_LOCAL[name]))
    _nl6_route(spec, alloc, routers, middlewares, services)
    http = {"routers": routers, "middlewares": middlewares, "services": services}
    if transports:
        http["serversTransports"] = transports
    return {"http": http}


def _opennms_datasource(name: str, type_: str, url: str, default: bool) -> dict[str, Any]:
    ds: dict[str, Any] = {
        "name": name,
        "type": type_,
        "orgId": 1,
        "access": "proxy",
        "url": url,
        # The Core's certificate is self-signed.
        "jsonData": {"tlsSkipVerify": True},
    }
    if default:
        ds["isDefault"] = True
    ds.update(
        {
            "basicAuth": True,
            "basicAuthUser": OPENNMS_USER,
            "secureJsonData": {"basicAuthPassword": OPENNMS_PASSWORD},
            "editable": True,
        }
    )
    return ds


def opennms_datasources(url: str) -> list[dict[str, Any]]:
    """The Grafana datasources of the OpenNMS app for the Core at `url`, ending in /opennms.

    Performance is the default datasource.
    """
    return [
        _opennms_datasource(name, type_, url, i == 0)
        for i, (name, type_) in enumerate(
            (
                ("OpenNMS Performance", "opennms-performance-datasource"),
                ("OpenNMS Entity", "opennms-entity-datasource"),
                ("OpenNMS Flow", "opennms-flow-datasource"),
            )
        )
    ]


def _prometheus_json(prometheus_type: str) -> dict[str, Any]:
    return {
        "httpMethod": "POST",
        "manageAlerts": False,
        "prometheusType": prometheus_type,
        "cacheLevel": "Low",
    }


def prometheus_datasource(url: str) -> dict[str, Any]:
    """The Grafana datasource of the Prometheus at `url`."""
    return {
        "name": "Prometheus",
        "type": "prometheus",
        "orgId": 1,
        "access": "proxy",
        "url": url,
        "jsonData": _prometheus_json("Prometheus"),
        "editable": True,
    }


def store_datasource(kind: str, url: str) -> dict[str, Any]:
    """The Grafana datasource of the metric store of `kind` at `url`, its Prometheus API.

    `kind` is victoriametrics or mimir. The datasource's uid is the kind.
    """
    name, prom_type = {
        "victoriametrics": ("VictoriaMetrics", "Prometheus"),
        "mimir": ("Mimir", "Mimir"),
    }[kind]
    return {
        "name": name,
        "type": "prometheus",
        "uid": kind,
        "orgId": 1,
        "access": "proxy",
        "url": url,
        # OpenNMS collects on a 300 s cycle.
        "jsonData": {**_prometheus_json(prom_type), "timeInterval": "300s"},
        "editable": True,
    }


def pyroscope_datasource(url: str) -> dict[str, Any]:
    """The Grafana datasource of the Pyroscope at `url`, with the uid pyroscope."""
    return {
        "name": "Pyroscope",
        "type": "grafana-pyroscope-datasource",
        "uid": "pyroscope",
        "orgId": 1,
        "access": "proxy",
        "url": url,
        "jsonData": {"minStep": "15s"},
        "editable": True,
    }


def grafana_datasources(spec: Spec, alloc: Allocation) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cores = _nodes(alloc, "opennms-core", spec)
    if cores:
        port = spec.components[cores[0].component].kind.ports["web"]
        out += opennms_datasources(f"https://{cores[0].mgmt}:{port}/opennms")
    out.append(prometheus_datasource("http://localhost:9090/prometheus"))
    db = _peer_addr(spec, alloc, "database")
    if db is not None:
        out.append(
            {
                "name": "PostgreSQL",
                "type": "postgres",
                "orgId": 1,
                "access": "proxy",
                "url": f"{db}:5432",
                "database": OPENNMS_DB_NAME,
                "user": OPENNMS_DB_USER,
                "secureJsonData": {"password": "{{ opennms_datasource_db_password }}"},
                "jsonData": {
                    "postgresVersion": 1500,
                    "sslmode": "disable",
                    "tlsAuth": False,
                    "tlsSkipVerify": True,
                },
                "editable": True,
            }
        )
    out.append(pyroscope_datasource(f"http://localhost:{PYROSCOPE_PORT}"))
    store = _store(spec, alloc)
    if store is not None:
        kind, node = store
        port = spec.components[node.component].kind.ports["http"]
        out.append(store_datasource(kind, f"http://{node.mgmt}:{port}/prometheus"))
    return out


def _peer_port(spec: Spec, comp: Component, role: str, port: str) -> int:
    return spec.components[comp.peers[role][0]].kind.ports[port]


def monitoring_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    kafka = _peer_addr(spec, alloc, "broker")
    db = _peer_addr(spec, alloc, "database")
    return {
        "olab_monitoring_prometheus": prometheus_config(spec, alloc),
        "olab_monitoring_traefik": traefik_dynamic(spec, alloc),
        "olab_monitoring_datasources": grafana_datasources(spec, alloc),
        "olab_monitoring_kafka": (
            f"{kafka}:{_peer_port(spec, comp, 'broker', 'broker')}" if kafka else None
        ),
        "olab_monitoring_postgres": (
            {"host": db, "port": _peer_port(spec, comp, "database", "postgresql")} if db else None
        ),
        "olab_monitoring_cn": node.hostname,
    }


def agent_vars(spec: Spec, alloc: Allocation, comp: Component) -> dict[str, Any]:
    """JMX exporter and Pyroscope agent vars for the OpenNMS JVMs of a lab with a monitoring VM.

    The JMX exporter is on whenever the lab has a monitoring VM.
    Pyroscope follows the monitoring VM's `profiling`.
    """
    mon = monitoring_component(spec)
    if mon is None:
        return {}
    out: dict[str, Any] = {}
    if comp.kind.name in _JMX:
        out[_JMX[comp.kind.name][1]] = JMX_PORT
    if not mon.profiling:
        return out
    node = _monitor_node(spec, alloc)
    assert node is not None
    server = f"http://{node.mgmt}:{PYROSCOPE_PORT}"
    if comp.kind.name == "opennms-core":
        out["opennms_jvm_conf"] = {
            "PYROSCOPE_AGENT_ENABLED": 1,
            "PYROSCOPE_APPLICATION_NAME": "opennms-core",
            "PYROSCOPE_SERVER_ADDRESS": server,
        }
    elif comp.kind.name == "opennms-minion":
        out["opennms_minion_pyroscope"] = {
            "PYROSCOPE_APPLICATION_NAME": "opennms-minion",
            "PYROSCOPE_SERVER_ADDRESS": server,
        }
    elif comp.kind.name == "opennms-sentinel":
        # No PYROSCOPE_AGENT_ENABLED: this agent reads it as a boolean, so the Core's `1` is false.
        out["opennms_sentinel_pyroscope"] = {
            "PYROSCOPE_APPLICATION_NAME": "opennms-sentinel",
            "PYROSCOPE_SERVER_ADDRESS": server,
        }
    return out
