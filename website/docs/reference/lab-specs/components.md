---
sidebar_position: 2
---

# Components

The key of each entry is the instance name.
It matches `^[a-z][a-z0-9-]{0,19}$`.
Each instance becomes one VM named `<name>-<instance>`, or `count` VMs named `<name>-<instance>-NN`.

| Field | Required | Type | Meaning |
| --- | --- | --- | --- |
| `kind` | yes | string | What the VM runs. See [Kinds](#kinds). |
| `version` | yes | string | Version handed to the role. Quote it, so `18` stays a string. |
| `resources` | yes | mapping | CPU, memory and disk, see [Resources](#resources). |
| `count` | no | integer >= 1 | Number of identical VMs. Default `1`. |
| `networks` | no | list of strings | Internal networks the VM joins, in NIC order, from the [fixed list](networks.md#networks). Default none. |
| `routes` | no | list of routes | Static [routes](networks.md#routes) on the VM. Default none. |
| `vars` | no | mapping | Variables passed to the role. They win over what olab sets; a mapping is merged one level deep into a mapping olab sets. |

A `monitoring` component has one more field, see [Monitoring](monitoring.md).
A `gateway` component has one more field, see [Gateway](gateway.md).

## Kinds

| Kind | Inventory group | Role | `version` sets | Default disk | Ports in endpoints |
| --- | --- | --- | --- | --- | --- |
| `postgresql` | `database` | `indigo423.opennms.stub_pgsql` | `pg_version` | 20 GiB | `postgresql` 5432 |
| `opennms-core` | `core` | `indigo423.opennms.opennms_core` | `opennms_version` | 40 GiB | `web` 8443 |
| `opennms-minion` | `minion` | `indigo423.opennms.opennms_minion` | `opennms_version` | 20 GiB | none |
| `opennms-sentinel` | `sentinel` | `indigo423.opennms.opennms_sentinel` | `opennms_version` | 20 GiB | none |
| `kafka` | `message_broker` | `indigo423.opennms.stub_kafka` | `kafka_version` | 50 GiB | `broker` 9092 |
| `elasticsearch` | `elasticsearch` | `indigo423.opennms.stub_elasticsearch` | `es_version` | 50 GiB | `http` 9200 |
| `mimir` | `mimir` | `indigo423.opennms.stub_mimir` | `mimir_version` | 50 GiB | `http` 8080 |
| `victoriametrics` | `victoriametrics` | `indigo423.opennms.stub_victoriametrics` | `victoriametrics_version` | 50 GiB | `http` 8428 |
| `nl6` | `net_sim` | `labmonkeys.nl6.nl6` | `nl6_version` | 20 GiB | `api` 8080 |
| `monitoring` | `monitoring` | `olab_monitoring` | `olab_monitoring_version`, a free label, use `"1"` | 30 GiB | `https` 443, see the [endpoints file](../commands/endpoints.md#the-endpoints-file) |
| `gateway` | `gateway` | `olab_gateway` | `olab_gateway_version`, a free label, use `"1"` | 10 GiB | `https` 443, see the [endpoints file](../commands/endpoints.md#the-endpoints-file) |

`kafka`, `elasticsearch`, `mimir` and `victoriametrics` run as one VM; a `count` above 1 is an error.
`monitoring` and `gateway` run as one VM and a spec has at most one of each.
A `gateway` takes no `networks`.
`opennms-minion` may have a `count`; all its VMs share one location.
`opennms-sentinel` may have a `count`; all its VMs share one Kafka consumer group.
Kafka hands each partition to one of them, and the lab's broker creates topics with one partition, so a second Sentinel stands by until `num.partitions` in the broker's `kafka_server_properties` is raised.

## Resources

`resources` sets what the VM gets, with the units Kubernetes uses:

```yaml
resources:
  cpu: 4
  memory: 16Gi
  disk: 120Gi
```

| Key | Required | Value |
|-----|----------|-------|
| `cpu` | yes | The vCPU count, a whole number from 1 to 64. |
| `memory` | yes | Whole `<n>Gi`, from 1Gi to 512Gi. |
| `disk` | no | The root disk as `<n>Gi`, from 1Gi to 2048Gi. |

Without `disk` the kind's default disk applies, see [Kinds](#kinds).
`G` is an error, because Kubernetes reads it as a decimal unit.
Write `Gi` instead.
`Mi` is an error too, because olab sizes memory in whole GiB, which every provider accepts as is.
A fractional CPU such as `500m` is an error, because a VM has whole vCPUs.
`requests` and `limits` from a Helm chart are errors too, because a VM has one fixed allocation.

## Wiring

olab wires components over the networks they share.
A component finds its peer as the one component of the right kind on a network both join, and uses the peer's address on that network.
`mgmt` is never used, with one exception for the monitor below.
`olab validate` reports a missing, ambiguous or unreachable peer with the component's location in the spec.

olab sets these role variables, unless `vars` sets them:

- `opennms-core` gets `opennms_datasource_db_host`, the address of the one `postgresql` component on a network both share.
  It is an error if there is not exactly one such component, or if it has a `count` above 1.
  Set `opennms_datasource_db_host` in the core's `vars` to point at a database olab does not manage.
- `opennms-core` that shares a network with a `kafka` gets `opennms_message_broker: kafka` and `opennms_properties_message_broker` with the broker's address as bootstrap server.
  Without a `kafka` the core keeps the collection's default.
  Two brokers on shared networks is an error.
- `opennms-core` that shares a network with an `elasticsearch` gets `opennms_elastic_flows` with `elasticUrl` pointing at it.
  The `stub_elasticsearch` role installs the OpenNMS drift plugin for the pair `es_version` and `drift_version`; an `elasticsearch` version other than the role default needs a matching `drift_version` in `vars`.
- `opennms-core` that shares a network with a `mimir` or `victoriametrics` gets `opennms_remotewrite` enabled with that store's write and read URLs.
  One metric store per core.
- `opennms-core` keeps the collection's web defaults: HTTPS on port 8443 with a self-signed certificate, an `https://%x%c/` base URL, and plain HTTP on 8980 bound to the VM's loopback.
  Traefik on a gateway or monitor reaches `/opennms` on 8443 without verifying the certificate, and so do the Grafana OpenNMS datasources.
  Set the collection's `opennms_web_*` and `opennms_tls_*` variables in `vars` to change this; ansible-opennms rejects `opennms.web.base-url` in `opennms_properties_webapp`.
- `opennms-minion` needs exactly one `kafka` on a shared network, and it must be the core's broker when the spec has a core.
  It gets `opennms_minion_kafka` with the broker as bootstrap server and `opennms_minion_controller` with the hostname as `id` and the instance name as `location`.
  Override the location with `vars: {opennms_minion_controller: {location: berlin}}`; the `id` stays.
- `opennms-sentinel` persists flows and needs exactly one `postgresql`, one `kafka` and one `elasticsearch`, each on a shared network.
  It also needs an `opennms-core` in the spec, because the Core creates the database schema.
  With `opennms_datasource_db_host` in its `vars` it needs no `postgresql`; a Core that sets the variable requires the same of its Sentinel.
  The broker must be the core's, and it must reach the `postgresql` on the same network as the core does.
  It gets `opennms_datasource_db_host`, `opennms_sentinel_kafka` with the broker as bootstrap server and the consumer group `OpenNMS`, `opennms_elastic_flows` with `elasticUrl` pointing at the `elasticsearch`, and `opennms_sentinel_controller` with the hostname as `id` and the instance name as `location`.
- `opennms-core` next to an `opennms-sentinel` must share a network with the same `elasticsearch`, because it reads the flows the Sentinel writes; otherwise it is an error.
  It then gets `opennms_core_flow_adapters_enabled: false`, so the Sentinel alone consumes the flow queues.
  This also stops the sFlow host metrics of the Core, which a Sentinel does not take over.
- `kafka` gets `kafka_server_properties`, the collection's single-broker defaults with `advertised.listeners` set to its address on the network its clients use.
  A broker advertises one address, so every core, minion and sentinel that uses it must share one network with it; otherwise it is an error.
  A broker nobody uses advertises on its first network.
- `mimir` gets `mimir_instance_addr`, its address on the network it shares with the core.
  Several cores must reach one `mimir` over the same network; otherwise it is an error.
- `postgresql` gets `postgres_listen_addresses: "*"` and `postgres_hba_permissions_v4` set to the CIDR of the network it shares with the core.
- `monitoring` joins `db` and `msgbus` like any client.
  It finds the one `postgresql` and the one `kafka` it shares a network with, when the lab has them.
  A lab with a `kafka` or `postgresql` the monitor shares no network with is an error.
  Its database network must be the one Core uses.
- `nl6` gets `nl6_net_interface`, its NIC on the network a routing component shares with it.

The monitor is the one exception to "mgmt is never used".
Prometheus scrapes the lab VMs and the agents push profiles to Pyroscope over `mgmt`.
With a monitoring VM, Core, Minion and Sentinel get `opennms_core_jmx_exporter_port`, `opennms_minion_jmx_exporter_port` and `opennms_sentinel_jmx_exporter_port` set to 9299, independent of `profiling`.
Prometheus scrapes them over `mgmt` as the `jmx` job, labelled `app=core`, `app=minion` or `app=sentinel`.
Spec `vars` still win.

Database passwords are generated once per deployment and passed to every play.
