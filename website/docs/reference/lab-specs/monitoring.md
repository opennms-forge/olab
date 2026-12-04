---
sidebar_position: 5
---

# Monitoring

A `monitoring` component is one VM with Grafana, Prometheus and Pyroscope for the lab.
It has the [component fields](components.md) and one more.
[Add a monitoring VM](../../build-your-own-lab/monitoring-vm.md) walks through using one.

| Field | Required | Type | Meaning |
| --- | --- | --- | --- |
| `profiling` | no | boolean | Default `true`. Installs Pyroscope agents on Core, Minion and Sentinel. |

The monitor joins only the networks it lists.
List the ones it shares with PostgreSQL and Kafka, for example `networks: [db, msgbus]`.
The monitor has no outside NIC.
`outside` on a monitor fails with `moved to a gateway component in olab 0.7.0; add a component of kind gateway and put outside there`.

How olab wires the monitor to the other components is under [Wiring](components.md#wiring).
