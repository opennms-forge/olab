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

`catalog/core-single.yml` runs PostgreSQL 18, OpenNMS Horizon Core 36.0.6 and the nl6 network simulator.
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
Elasticsearch 8.18.2 runs with the OpenNMS drift plugin, which Horizon 36 needs for flow queries.
The ten VMs take 25 vCPU, 57 GiB of memory and 340 GiB of disk.
Like `core-kafka-gateway`, it needs an `outside` network in the provider config, see [Add a gateway](gateway.md).
