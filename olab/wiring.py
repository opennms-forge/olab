# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Compute per-host Ansible vars and static routes from a spec and its allocation.

Which peer a component talks to, and over which network, is resolved by `olab.spec`.
This module only turns those peers into addresses and role variables.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from olab.allocate import Allocation, Node
from olab.gateway import gateway_vars
from olab.monitoring import agent_vars, monitoring_vars
from olab.nics import nic_name
from olab.spec import (
    Component,
    Spec,
    SpecError,
    _shared,
    routed_cidr,
)

# The pinned stub_kafka role applies this dict verbatim for a single broker, so the
# whole thing is written with the advertised address filled in.
KAFKA_SERVER_PROPERTIES: dict[str, Any] = {
    "process.roles": "broker,controller",
    "node.id": 1,
    "controller.quorum.voters": "1@localhost:9093",
    "listeners": "PLAINTEXT://:9092,CONTROLLER://:9093",
    "inter.broker.listener.name": "PLAINTEXT",
    "advertised.listeners": "PLAINTEXT://localhost:9092",
    "controller.listener.names": "CONTROLLER",
    "listener.security.protocol.map": (
        "CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT,SSL:SSL,"
        "SASL_PLAINTEXT:SASL_PLAINTEXT,SASL_SSL:SASL_SSL"
    ),
    "num.network.threads": 3,
    "num.io.threads": 8,
    "socket.send.buffer.bytes": 102400,
    "socket.receive.buffer.bytes": 102400,
    "socket.request.max.bytes": 104857600,
    "num.partitions": 1,
    "num.recovery.threads.per.data.dir": 1,
    "offsets.topic.replication.factor": 1,
    "transaction.state.log.replication.factor": 1,
    "transaction.state.log.min.isr": 1,
    "log.retention.hours": 168,
    "log.retention.check.interval.ms": 300000,
    "log.dirs": "{{ kafka_log_dir }}",
}


def _nodes(alloc: Allocation, comp: str) -> list[Node]:
    return [n for n in alloc.nodes if n.component == comp]


def peer_address(alloc: Allocation, peer: tuple[str, str]) -> str:
    """Address of a peer's first VM on the network the peer is reached on."""
    name, net = peer
    return str(_nodes(alloc, name)[0].internal[net])


def peer_endpoint(spec: Spec, alloc: Allocation, peer: tuple[str, str], port: str) -> str:
    """`address:port` of a peer, the port taken from its kind's registry entry."""
    return f"{peer_address(alloc, peer)}:{spec.components[peer[0]].kind.ports[port]}"


def _core_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    # The collection serves the web UI over HTTPS with an https:// base URL by default, which
    # is what Traefik on a gateway or monitor needs, so olab sets no web variables.
    out: dict[str, Any] = {}
    if "database" in comp.peers:
        out["opennms_datasource_db_host"] = peer_address(alloc, comp.peers["database"])
    if "broker" in comp.peers:
        out["opennms_message_broker"] = "kafka"
        out["opennms_properties_message_broker"] = {
            "org.opennms.activemq.broker.disable": True,
            "org.opennms.core.ipc.strategy": "kafka",
            "org.opennms.core.ipc.sink.initialSleepTime": 60000,
            "org.opennms.core.ipc.kafka.bootstrap.servers": (
                peer_endpoint(spec, alloc, comp.peers["broker"], "broker")
            ),
        }
    if "flows" in comp.peers:
        out["opennms_elastic_flows"] = {
            "elasticUrl": f"http://{peer_endpoint(spec, alloc, comp.peers['flows'], 'http')}"
        }
        # A Sentinel that writes to the same store persists the flows; the Core only reads them.
        if any(
            c.kind.name == "opennms-sentinel" and c.peers["flows"][0] == comp.peers["flows"][0]
            for c in spec.components.values()
        ):
            out["opennms_core_flow_adapters_enabled"] = False
    if "timeseries" in comp.peers:
        store, _ = comp.peers["timeseries"]
        base = f"http://{peer_endpoint(spec, alloc, comp.peers['timeseries'], 'http')}"
        if spec.components[store].kind.name == "mimir":
            write, read = f"{base}/api/v1/push", f"{base}/prometheus/api/v1"
        else:
            write, read = f"{base}/api/v1/write", f"{base}/prometheus/api/v1"
        out["opennms_remotewrite"] = {"enabled": True, "write_url": write, "read_url": read}
    return out


def _minion_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    return {
        "opennms_minion_kafka": {
            "bootstrap.servers": peer_endpoint(spec, alloc, comp.peers["broker"], "broker")
        },
        "opennms_minion_controller": {"id": node.hostname, "location": comp.name},
    }


def _sentinel_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "database" in comp.peers:
        out["opennms_datasource_db_host"] = peer_address(alloc, comp.peers["database"])
    return {
        **out,
        # The role's own default would take the broker's mgmt address from the inventory.
        "opennms_sentinel_kafka": {
            "bootstrap.servers": peer_endpoint(spec, alloc, comp.peers["broker"], "broker"),
            # One group for all Sentinels, so they split the flows between them.
            "group.id": "OpenNMS",
        },
        "opennms_elastic_flows": {
            "elasticUrl": f"http://{peer_endpoint(spec, alloc, comp.peers['flows'], 'http')}"
        },
        "opennms_sentinel_controller": {"id": node.hostname, "location": comp.name},
    }


def _kafka_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    if "clients" not in comp.peers:
        return {}
    props = dict(KAFKA_SERVER_PROPERTIES)
    props["advertised.listeners"] = (
        f"PLAINTEXT://{peer_endpoint(spec, alloc, comp.peers['clients'], 'broker')}"
    )
    return {"kafka_server_properties": props}


def _mimir_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    if "core" not in comp.peers:
        return {}
    return {"mimir_instance_addr": str(node.internal[comp.peers["core"][1]])}


def _pg_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    nets: list[str] = []
    for other in spec.components.values():
        peer = other.peers.get("database")
        if peer is not None and peer[0] == comp.name and peer[1] not in nets:
            nets.append(peer[1])
    if not nets and comp.networks:
        nets = [comp.networks[0]]
    out: dict[str, Any] = {"postgres_listen_addresses": "*"}
    if nets:
        out["postgres_hba_permissions_v4"] = str(alloc.networks[nets[0]].cidr)
    return out


def _nl6_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    net = None
    for other in spec.components.values():
        if any(r.via == comp.name for r in other.routes):
            shared = _shared(other, comp)
            if shared:
                net = shared[0]
                break
    if net is None and comp.networks:
        net = comp.networks[0]
    if net is None:
        return {}
    return {"nl6_net_interface": nic_name(alloc.provider, 1 + comp.networks.index(net))}


_VARS: dict[str, Callable[[Spec, Allocation, Component, Node], dict[str, Any]]] = {
    "opennms-core": _core_vars,
    "opennms-minion": _minion_vars,
    "opennms-sentinel": _sentinel_vars,
    "kafka": _kafka_vars,
    "mimir": _mimir_vars,
    "postgresql": _pg_vars,
    "nl6": _nl6_vars,
    "monitoring": monitoring_vars,
    "gateway": gateway_vars,
}


def _merge_vars(derived: dict[str, Any], spec_vars: dict[str, Any]) -> None:
    """Spec vars win; a mapping is merged one level deep into a derived mapping."""
    for key, value in spec_vars.items():
        if isinstance(value, dict) and isinstance(derived.get(key), dict):
            derived[key] = {**derived[key], **value}
        else:
            derived[key] = value


def derived_vars(spec: Spec, alloc: Allocation, comp: Component, node: Node) -> dict[str, Any]:
    """The role vars olab derives for one node from its peers, without the spec's own `vars`."""
    derive = _VARS.get(comp.kind.name)
    return {} if derive is None else derive(spec, alloc, comp, node)


def host_vars(spec: Spec, alloc: Allocation) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for node in alloc.nodes:
        comp = spec.components[node.component]
        v: dict[str, Any] = {comp.kind.version_var: comp.version}
        v.update(derived_vars(spec, alloc, comp, node))
        v.update(agent_vars(spec, alloc, comp))
        _merge_vars(v, comp.vars)
        out[node.hostname] = v
    return out


def routes(spec: Spec, alloc: Allocation) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for node in alloc.nodes:
        comp = spec.components[node.component]
        rs: list[tuple[str, str]] = []
        for i, r in enumerate(comp.routes):
            via = spec.components[r.via]
            # load_spec refused a route via a component that routes no network without `to`.
            to = r.to or routed_cidr(via)
            where = f"components.{comp.name}.routes[{i}]"
            shared = _shared(comp, via)
            if not shared:
                msg = f"{comp.name} and {r.via} share no internal network"
                raise SpecError(f"{where}.via", msg)
            hop = _nodes(alloc, r.via)[0].internal[shared[0]]
            rs.append((to, str(hop)))
        out[node.hostname] = rs
    return out
