# Component kinds for distributed labs

Status: draft for review, 2026-10-30.
Owner: Ronny Trommer.

## Intent

olab knows three kinds: `postgresql`, `opennms-core` and `nl6`.
opennms-benchmark deploys more from the same Ansible collection: Kafka, Minion, Elasticsearch, Mimir and VictoriaMetrics.
A user should be able to place these in an olab spec the way they place a database today.

The first lab this enables is a distributed monitoring setup: Core and a Minion talk over Kafka, and the Minion polls simulated devices at a remote site.
The point of such a lab is to observe traffic where it belongs.
Each conversation (Core to database, Core to broker, Minion to devices) runs on its own network segment, so a capture or a graph on one segment shows one conversation.

## Goals

- A spec can declare `kafka`, `opennms-minion`, `elasticsearch`, `mimir` and `victoriametrics` components.
- Network names are a fixed vocabulary that says which traffic lives on a segment.
- olab wires the components together from their shared segments, as it already does for Core and PostgreSQL.
- A catalog spec `core-minion-kafka` brings up the distributed lab on both providers.
- All components keep coming from the pinned `indigo423.opennms` collection.

## Non-goals

- Multi-node clusters of Kafka, Elasticsearch, Mimir or VictoriaMetrics. `count` stays 1 for these kinds in this iteration.
- Sentinel.
- Kafka producer forwarding of metrics, Minion syslog and trap listeners, Grafana and a monitoring node.
  opennms-benchmark does these with repo-local roles, which olab does not accept.
- Policing which kind may join which segment.
  The vocabulary fixes the names; wiring errors catch a Core that finds no database.
- Provisioning nodes into Core.
  `olab up` ends with Core, Kafka, Minion and nl6 running and connected, and the Minion registered in its location.
  Creating a requisition so the Minion polls the nl6 devices is a manual step or a later iteration, as it is for `core-single` today.

## Anti-goals

- A spec that validates but produces a Core talking to a broker over `mgmt`.
  Wiring must only ever use addresses on shared internal segments.
- Silent fallbacks.
  When a Minion finds no Kafka, `olab validate` fails with a location in the spec.
- A component that is told to reach a peer at an address it has no interface for.

## What exists

- `olab/kinds.py` holds `KINDS`, a registry of frozen `Kind` dataclasses: inventory group, role, version variable, ports, routed CIDR, default disk.
- `olab/spec.py` validates the YAML against `olab/schema/spec-v1.json`, then resolves kinds, sizes, networks and routes.
  Internal network names currently match `^[a-z][a-z0-9-]{0,14}$` and are free-form.
  `mgmt` is implicit and may not be listed.
- `olab/wiring.py` derives host variables per kind.
  `_core_vars` finds exactly one `postgresql` on a shared segment and sets `opennms_datasource_db_host` to its address there.
  `_pg_vars` opens pg_hba for that segment.
  `_nl6_vars` picks the NIC on the routed segment.
  `routes()` resolves `{via: X}` to X's address on the first shared segment.
- `olab/inventory.py` groups hosts by `kind.group`; `ansible/site.yml` has one play per group, and `tests/test_site_kinds.py` checks that every kind has a play and pins the play order.
- `catalog/core-single.yml` and its copy `tests/fixtures/core-single.yml` are the only spec.
- `docs/spec-reference.md` documents kinds, networks, routes and wiring.

The pinned collection (`ansible-opennms` v0.14.1) provides the roles and variables below.
The builder should verify each against the installed collection before relying on it.

| Role | Version variable | Default | Wiring variables |
|---|---|---|---|
| `stub_kafka` | `kafka_version` | 4.2.0 | `kafka_server_properties` (full dict, single broker: `advertised.listeners` is left as written) |
| `opennms_minion` | `opennms_version` | 36.0.4 | `opennms_minion_kafka."bootstrap.servers"`, `opennms_minion_controller.{id,location}` |
| `stub_elasticsearch` | `es_version` | 8.18.2 | listens on all addresses, port 9200 |
| `stub_mimir` | `mimir_version` | 3.0.4 | `mimir_instance_addr`, HTTP port 8080 |
| `stub_victoriametrics` | `victoriametrics_version` | 1.151.0 | HTTP port 8428, listens on all addresses |
| `opennms_core` | `opennms_version` | | `opennms_message_broker`, `opennms_properties_message_broker` (full dict), `opennms_elastic_flows`, `opennms_remotewrite.{enabled,write_url,read_url}` |

## Decisions

### Segment vocabulary

Network names become an enum in the schema: `db`, `msgbus`, `sim`, `es`, `metrics`.
Hyphenated lower case, no prefix, because the key is already `networks`.
`db` stays `db` rather than `psql`: it is in the catalog, the docs and the tests, and PostgreSQL is the only thing that will sit there.
`mgmt` stays implicit.
Address allocation does not change: segments still get `198.18.<k>.0/24` in order of first appearance.

An unknown name fails validation with the list of allowed names, like an unknown kind does today.

### New kinds

| Kind | Group | Role | Version variable | Ports | Disk |
|---|---|---|---|---|---|
| `kafka` | `message_broker` | `indigo423.opennms.stub_kafka` | `kafka_version` | `broker: 9092` | 50 |
| `opennms-minion` | `minion` | `indigo423.opennms.opennms_minion` | `opennms_version` | none | 20 |
| `elasticsearch` | `elasticsearch` | `indigo423.opennms.stub_elasticsearch` | `es_version` | `http: 9200` | 50 |
| `mimir` | `mimir` | `indigo423.opennms.stub_mimir` | `mimir_version` | `http: 8080` | 50 |
| `victoriametrics` | `victoriametrics` | `indigo423.opennms.stub_victoriametrics` | `victoriametrics_version` | `http: 8428` | 50 |

Group names follow the collection's own `*_cluster_group` defaults so cluster support later needs no rename.
The `version` field of a component is passed as the role's version variable unchanged, as today.
`count` greater than 1 is a spec error for `kafka`, `elasticsearch`, `mimir` and `victoriametrics` in this iteration.
`opennms-minion` may have `count` greater than 1; all instances share one location.

`ansible/site.yml` gets one play per new group, in this order: `olab_nodes`, `database`, `message_broker`, `elasticsearch`, `mimir`, `victoriametrics`, `core`, `minion`, `net_sim`.
Backing services before Core, Core before Minion, nl6 last as today.
The Core play keeps its web UI wait.

### Wiring

All wiring follows the existing pattern: find the one peer of kind X on a segment shared with this component, take its address on that segment.
Role dicts that the collection does not merge are written in full.

**Peer resolution moves into spec loading** (my call).
Today the "exactly one postgresql on a shared segment" check runs in `wiring.py` during `up`, after allocation, so `olab validate` does not catch it.
Which peer a component uses, and over which segment, is a property of the spec alone.
`load_spec` resolves it and raises the spec errors below; `wiring.py` only turns a resolved peer and segment into an address.
The existing Core and PostgreSQL check moves with it, so `validate` starts catching that too.

**Kafka.**
`kafka_server_properties` is the collection's default dict with `advertised.listeners` set to `PLAINTEXT://<own address>:9092`.
A broker advertises one address, so every `opennms-core` and `opennms-minion` that uses it must share the same segment with it (my call).
That segment is the broker's client segment and the advertised address is the broker's address on it.
A client that shares only another segment with the broker is a spec error naming the client.
A broker with no clients advertises its address on its first segment.
The collection leaves single-broker properties untouched, so the full dict must be written.

**Core with Kafka.**
When exactly one `kafka` shares a segment with the Core, the Core gets `opennms_message_broker: kafka` and `opennms_properties_message_broker` with `bootstrap.servers` set to the broker's address on that segment.
With no Kafka, nothing is set and the Core keeps the collection default.
More than one Kafka on shared segments is a spec error.

**Minion.**
A Minion needs exactly one `kafka` on a shared segment; none or several is a spec error.
It gets `opennms_minion_kafka."bootstrap.servers"` set to that address and `opennms_minion_controller` with `id` set to the hostname and `location` set to the component name.
The spec may override the location through `vars`.
A Minion and a Core in the same spec must resolve to the same broker; otherwise a spec error names the Minion.

**Core with Elasticsearch.**
When exactly one `elasticsearch` shares a segment with the Core, the Core gets `opennms_elastic_flows` with `elasticUrl: http://<address>:9200`.
Several is a spec error.
The exact key set of that dict is the builder's to confirm from the collection's flow persistence template.

**Core with a metric store.**
When exactly one `mimir` or `victoriametrics` shares a segment with the Core, the Core gets `opennms_remotewrite` with `enabled: true` and the store's URLs on that address.
Mimir: write `http://<address>:8080/api/v1/push`, read `http://<address>:8080/prometheus/api/v1`.
VictoriaMetrics: write `http://<address>:8428/api/v1/write`, read `http://<address>:8428/prometheus/api/v1`.
A Core with both a Mimir and a VictoriaMetrics on shared segments is a spec error.

**Mimir.**
`mimir_instance_addr` is set to Mimir's address on the segment it shares with the Core, so it does not advertise its `mgmt` address.

**PostgreSQL** and **nl6** wiring do not change.
`routes` do not change: in the distributed lab the Minion carries `routes: [{via: nl6}]` and the Core has no route to `sim`.

A value the spec sets in `vars` wins over what olab derives.
When both are mappings, the spec's keys are merged one level deep over the derived ones (my call), so `vars: {opennms_minion_controller: {location: berlin}}` changes the location and keeps the derived `id`.
Scalars and lists replace as today.
This applies to every kind, which changes nothing for the existing ones because they derive no mappings.

### Catalog

New spec `catalog/core-minion-kafka.yml`, copied to `tests/fixtures/`:

```yaml
olab: 1
name: core-minion-kafka
description: Core and Minion over Kafka; the Minion polls nl6 at a remote site.
components:
  database: {kind: postgresql, version: "18", size: c2-m4, networks: [db]}
  kafka: {kind: kafka, version: "4.2.0", size: c2-m4, networks: [msgbus]}
  core:
    kind: opennms-core
    version: "36.0.5"
    size: c4-m16
    networks: [db, msgbus]
  minion:
    kind: opennms-minion
    version: "36.0.5"
    size: c2-m4
    networks: [msgbus, sim]
    routes: [{via: nl6}]
  nl6: {kind: nl6, version: "0.37.1", size: c2-m4, networks: [sim]}
external: {}
post_deploy: []
```

`core-single.yml` is unchanged.
The Elasticsearch and metric store kinds get no catalog spec in this iteration; a spec test covers their wiring.

### Documentation

`docs/spec-reference.md` gains the segment vocabulary with the traffic each segment carries, the new kinds table, and the wiring rules above.
`README.md` lists the new catalog spec where it lists `core-single`.

## Constraints

- No new collections.
  Everything comes from the `indigo423.opennms` pin in `ansible/requirements.yml`.
- `make check` stays green: schema, `tests/test_site_kinds.py` play order, identifier guard (documentation addresses only).
- Both providers.
  The design adds no provider-specific input; NIC naming already comes from `nic_name`.
- Two files per catalog spec, as today.
- The v0.14.1 collection is not what is installed locally; run `make setup` and check the variables table against that checkout before writing the Kafka and Core dicts.

## Left to the builder

- Where the segment enum lives: the JSON schema alone, or a Python constant the schema and the docs are generated from.
- How resolved peers are carried from `spec.py` to `wiring.py` (fields on `Component`, or a separate structure) and how wiring functions are organised once there are eight kinds.
- The exact `opennms_elastic_flows` keys and whether Elasticsearch needs anything beyond the role defaults for a single node.
- Whether to set the Core's `org.opennms.core.ipc.sink.initialSleepTime` as the benchmark does, or keep the collection default.
- Test layout, as long as each wiring rule and each spec error above has a test.
- Catalog version values are copied from the collection defaults at the time of writing; the builder may bump them to the current defaults.
