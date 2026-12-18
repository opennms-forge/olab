---
sidebar_position: 1
---

# Catalog

The catalog holds ready-made lab specs.
Run one as it is, or copy it next to your experiment and change it, as [Write a spec](write-a-spec.md) describes.
The [lab spec reference](../reference/lab-specs/index.md) lists every field.
The olab image carries every spec under `/opt/olab/catalog/`, so the in-image path works from any directory.

```sh
olab validate -f /opt/olab/catalog/core-single.yml
olab up -f /opt/olab/catalog/core-single.yml
```

Run `olab up` again to re-apply a spec, for example after changing a version or `vars`.
Changing the components, their `count` or their networks needs `olab down` first.

## core-single

`catalog/core-single.yml` runs PostgreSQL 18, OpenNMS Horizon Core 37.0.0 and the nl6 network simulator.
It is the lab the quickstarts bring up.

## core-minion-kafka

`catalog/core-minion-kafka.yml` adds Kafka and a Minion.
Core and Minion talk over Kafka on their own network, and the Minion reaches the nl6 devices at a remote site.
The lab comes up connected but empty.
Create a requisition in the `minion` location to start polling.

## core-kafka-monitor

`catalog/core-kafka-monitor.yml` adds a monitoring VM to that lab.
It serves Grafana, Prometheus, Pyroscope and, for what the lab has, OpenNMS, nl6, Kafka and pgAdmin.
All of them sit behind one HTTPS address on the mgmt network.

## core-kafka-gateway

`catalog/core-kafka-gateway.yml` is the same lab with a gateway.
The lab sits on its own isolated mgmt network and everything enters through the gateway.
It needs an `outside` network in the provider config, see [Add a gateway](gateway.md).

## core-sentinel-flows

`catalog/core-sentinel-flows.yml` is a lab for a small flow benchmark.
It runs PostgreSQL, Kafka, Elasticsearch, VictoriaMetrics, a Core, one Sentinel, one Minion, nl6, a monitoring VM and a gateway.
The Minion receives flows and hands them to Kafka, and the Sentinel alone persists them to Elasticsearch.
The Core reads flows from Elasticsearch and writes its time series to VictoriaMetrics.
Elasticsearch 8.18.2 runs without the OpenNMS drift plugin, which the pinned `stub_elasticsearch` role does not install.
The ten VMs take 25 vCPU, 57 GiB of memory and 340 GiB of disk.
Like `core-kafka-gateway`, it needs an `outside` network in the provider config, see [Add a gateway](gateway.md).

## compose-core-single

`catalog/compose-core-single.yml` runs the `core-single` lab as containers on the `compose` provider.
It is sized for a laptop: the Core gets 2 CPUs and 6 GiB, PostgreSQL and nl6 1 CPU and 1 GiB each.
The Core serves its web UI over plain HTTP, published on 127.0.0.1 only.
The [Compose quickstart](../quickstart/compose.md) brings it up.

## compose-minion-kafka

`catalog/compose-minion-kafka.yml` runs the `core-minion-kafka` lab as containers on the `compose` provider.
Kafka gets 1 CPU and 2 GiB, the Minion 1 CPU and 4 GiB.
The rest is sized as in `compose-core-single`.
The lab takes 14 GiB of memory.
Give the engine 16 GiB, as the [Compose quickstart](../quickstart/compose.md#before-you-start) explains.
The Minion reaches the nl6 devices, the Core does not.
Create a requisition in the `minion` location to start polling.

## compose-flows

`catalog/compose-flows.yml` runs the `core-sentinel-flows` lab as containers on the `compose` provider, without the monitoring VM and the gateway.
The Minion receives flows and hands them to Kafka, and the Sentinel alone persists them to Elasticsearch.
The Core reads flows from Elasticsearch and writes its time series to VictoriaMetrics.
Elasticsearch runs as a single node without security and without the OpenNMS drift plugin.
The Core gets 2 CPUs and 5 GiB.
The Minion and the Sentinel get 1 CPU and 4 GiB each, Kafka and Elasticsearch 1 CPU and 2 GiB each.
Every other container gets 1 CPU and 1 GiB.
The lab takes 20 GiB of memory.
Give the engine 22 GiB, as the [Compose quickstart](../quickstart/compose.md#before-you-start) explains.
The Core downloads the Prometheus remote write plugin from its GitHub release on first start, so the engine needs internet access.
To send flows, create nl6 devices that export to the Minion's `sim` address on port 9999.
