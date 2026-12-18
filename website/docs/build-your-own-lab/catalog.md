---
sidebar_position: 1
---

# Catalog

The catalog holds ready-made lab specs.
Run one as it is, or copy it next to your experiment and change it, as [Write a spec](write-a-spec.md) describes.
The [lab spec reference](../reference/lab-specs/index.md) lists every field.
The olab image carries every spec under `/opt/olab/catalog/`, so the in-image path works from any directory.

```sh
olab validate -f /opt/olab/catalog/core.yml
olab up -f /opt/olab/catalog/core.yml
```

Run `olab up` again to re-apply a spec, for example after changing a version or `vars`.
Changing the components, their `count` or their networks needs `olab down` first.

## Names

The [table in the repository](https://code.no42.org/no42/olab/src/branch/main/catalog/README.md) lists the CPUs, memory and disk of every spec.

A name is `[vm-|compose-]<lab>[-<extra>]`.
The prefix tells you where the lab can run:

| Name starts with | Runs on |
| --- | --- |
| no prefix | VMs and Compose |
| `vm-` | VMs only: Proxmox, KVM or vSphere |
| `compose-` | Compose only |

The lab is `core`, `minion` or `flows`, and an extra is one thing added to it.
Every lab has nl6, so no name mentions it.

The specs without a prefix have the smallest sizes that work on both.
For a load test, copy the spec and raise its `resources`.

## core

`catalog/core.yml` runs PostgreSQL 18, OpenNMS Horizon Core 37.0.0 and the nl6 network simulator.
It is the lab the quickstarts bring up.
The Core gets 2 CPUs and 6 GiB, PostgreSQL and nl6 1 CPU and 1 GiB each.
On Compose the Core serves its web UI over plain HTTP, published on 127.0.0.1 only.

## core-victoria

`catalog/core-victoria.yml` adds VictoriaMetrics to `core`.
The Core writes its time series there instead of to RRD files.
It gets the Prometheus remote write plugin from its GitHub release, so the Core needs internet access.

## minion

`catalog/minion.yml` adds Kafka and a Minion to `core`.
Core and Minion talk over Kafka on their own network.
The Minion reaches the nl6 devices at a remote site, the Core does not.
The lab comes up connected but empty.
Create a requisition in the `minion` location to start polling.

## flows

`catalog/flows.yml` adds Elasticsearch and VictoriaMetrics to `minion`.
The Minion receives flows and hands them to Kafka, and the Core persists them to Elasticsearch.
The Core writes its time series to VictoriaMetrics, with the same plugin as `core-victoria`.
Elasticsearch runs as a single node without the OpenNMS drift plugin.
To send flows, create nl6 devices that export to the Minion's `sim` address on port 9999.

## flows-sentinel

`catalog/flows-sentinel.yml` adds a Sentinel to `flows`.
The Sentinel alone persists the flows to Elasticsearch, and the Core only reads them.
Everything else is the same, so the two labs show what a Sentinel changes.

## vm-minion-monitor

`catalog/vm-minion-monitor.yml` adds a monitoring VM to `minion`, with bigger VMs.
It serves Grafana, Prometheus, Pyroscope and, for what the lab has, OpenNMS, nl6, Kafka and pgAdmin.
All of them sit behind one HTTPS address on the mgmt network.

## vm-minion-gw

`catalog/vm-minion-gw.yml` is the same lab with a gateway.
The lab sits on its own isolated mgmt network and everything enters through the gateway.
It needs an `outside` network in the provider config, see [Add a gateway](gateway.md).

## vm-flows-sentinel-gw

`catalog/vm-flows-sentinel-gw.yml` is a lab for a small flow benchmark.
It is `flows-sentinel` with bigger VMs, a monitoring VM and a gateway.
Like `vm-minion-gw`, it needs an `outside` network in the provider config.
