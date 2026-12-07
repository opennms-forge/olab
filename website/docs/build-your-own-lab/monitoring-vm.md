---
sidebar_position: 4
---

# Add a monitoring VM

A spec may hold one component of kind `monitoring`.
It is a VM with Grafana, Prometheus, Pyroscope and a Traefik reverse proxy.
pgAdmin, Kafka and OpenNMS and nl6 links appear when the lab has those components.
[`core-kafka-monitor`](catalog.md#core-kafka-monitor) in the catalog is a whole lab with one.

## Add the component

```yaml
monitor:
  kind: monitoring
  version: "1"
  resources:
    cpu: 2
    memory: 4Gi
  networks: [db, msgbus]
```

The monitor does not join networks on its own.
List the networks it shares with PostgreSQL and Kafka.
The [monitoring fields](../reference/lab-specs/monitoring.md) list the one extra field, and [Wiring](../reference/lab-specs/components.md#wiring) says what olab connects.
Internet access comes from the mgmt network, or from the gateway in a gateway lab.

## Open the tools

`olab up` prints one URL per line.
In a lab without a gateway the URLs are on the monitor's mgmt address.
In a lab with a [gateway](gateway.md) they are on the gateway's outside address.
The [endpoints file](../reference/commands/endpoints.md#the-endpoints-file) lists the URLs, the logins and where the passwords are.
The Applications table of [`olab web`](../reference/commands/web.md#the-lab-view) shows them with a button to copy each password.

## What it collects

Prometheus scrapes the JMX exporter on Core, Minion and Sentinel at port 9299, whenever the lab has a monitoring VM.
The `jmx` job labels targets `app=core`, `app=minion` or `app=sentinel`.
The JVM dashboards cover Core and Minion; the Sentinel has no dashboard of its own yet, so query its series in Explore.
Pyroscope agents on Core, Minion and Sentinel send profiles unless the component sets `profiling: false`.
