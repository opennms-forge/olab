# Spec reference

A spec is a YAML file that describes one lab.
`olab validate -f <spec>` checks it without touching a hypervisor.
Errors name the location in the spec, for example `components.core.routes[0].via`.

```yaml
olab: 1
name: core-single
description: PostgreSQL 18, Horizon Core 36.0.5 and nl6.
components:
  database: {kind: postgresql, version: "18", size: c2-m4, networks: [db]}
  core:
    kind: opennms-core
    version: "36.0.5"
    size: c4-m16
    networks: [db, sim]
    routes: [{via: nl6}]
  nl6: {kind: nl6, version: "0.40.2", size: c2-m4, networks: [sim]}
external: {}
post_deploy: []
```

## Top level

| Field | Required | Type | Meaning |
| --- | --- | --- | --- |
| `olab` | yes | integer | Spec format version. Must be `1`. |
| `name` | yes | string | Deployment name. Matches `^[a-z][a-z0-9-]{0,19}$`. Prefixes every VM name and names the state directory. |
| `description` | no | string | Free text. Default empty. |
| `components` | yes | mapping | Instance name to component. At least one entry. |
| `external` | no | mapping | Host name to external host. Default empty. |
| `post_deploy` | no | list of strings | Playbooks to run after the deployment. Default empty. |

Unknown keys are an error at every level, except inside `vars`.

## Components

The key of each entry is the instance name.
It matches `^[a-z][a-z0-9-]{0,19}$`.
Each instance becomes one VM named `<name>-<instance>`, or `count` VMs named `<name>-<instance>-NN`.

| Field | Required | Type | Meaning |
| --- | --- | --- | --- |
| `kind` | yes | string | What the VM runs. See the kinds table below. |
| `version` | yes | string | Version handed to the role. Quote it, so `18` stays a string. |
| `size` | yes | string | Size name, see below. |
| `count` | no | integer >= 1 | Number of identical VMs. Default `1`. |
| `networks` | no | list of strings | Internal networks the VM joins, in NIC order, from the fixed list below. Default none. |
| `routes` | no | list of routes | Static routes on the VM. Default none. |
| `vars` | no | mapping | Variables passed to the role. They win over what olab sets; a mapping is merged one level deep into a mapping olab sets. |

### Kinds

| Kind | Inventory group | Role | `version` sets | Default disk | Ports in endpoints |
| --- | --- | --- | --- | --- | --- |
| `postgresql` | `database` | `indigo423.opennms.stub_pgsql` | `pg_version` | 20 GiB | `postgresql` 5432 |
| `opennms-core` | `core` | `indigo423.opennms.opennms_core` | `opennms_version` | 40 GiB | `web` 8443 |
| `opennms-minion` | `minion` | `indigo423.opennms.opennms_minion` | `opennms_version` | 20 GiB | none |
| `kafka` | `message_broker` | `indigo423.opennms.stub_kafka` | `kafka_version` | 50 GiB | `broker` 9092 |
| `elasticsearch` | `elasticsearch` | `indigo423.opennms.stub_elasticsearch` | `es_version` | 50 GiB | `http` 9200 |
| `mimir` | `mimir` | `indigo423.opennms.stub_mimir` | `mimir_version` | 50 GiB | `http` 8080 |
| `victoriametrics` | `victoriametrics` | `indigo423.opennms.stub_victoriametrics` | `victoriametrics_version` | 50 GiB | `http` 8428 |
| `nl6` | `net_sim` | `labmonkeys.nl6.nl6` | `nl6_version` | 20 GiB | `api` 8080 |
| `monitoring` | `monitoring` | `olab_monitoring` | `olab_monitoring_version`, a free label, use `"1"` | 30 GiB | `https` 443, see `urls` below |
| `gateway` | `gateway` | `olab_gateway` | `olab_gateway_version`, a free label, use `"1"` | 10 GiB | `https` 443, see `urls` below |

`kafka`, `elasticsearch`, `mimir` and `victoriametrics` run as one VM; a `count` above 1 is an error.
`monitoring` and `gateway` run as one VM and a spec has at most one of each.
A `gateway` takes no `networks`.
`opennms-minion` may have a `count`; all its VMs share one location.

### Monitoring fields

One more field exists on a `monitoring` component.

| Field | Required | Type | Meaning |
| --- | --- | --- | --- |
| `profiling` | no | boolean | Default `true`. Installs Pyroscope agents on Core and Minion. |

The monitor joins only the networks it lists.
List the ones it shares with PostgreSQL and Kafka, for example `networks: [db, msgbus]`.
The monitor has no outside NIC.
`outside` on a monitor fails with `moved to a gateway component in olab 0.7.0; add a component of kind gateway and put outside there`.

### Gateway fields

One more field exists on a `gateway` component.

| Field | Required | Type | Meaning |
| --- | --- | --- | --- |
| `outside` | yes | mapping | How the gateway reaches the outside network. |

`outside` has these keys:

| Key | Required | Meaning |
| --- | --- | --- |
| `address` | yes | `dhcp`, or a CIDR such as `192.0.2.50/24`. |
| `gateway` | with a CIDR | Default gateway. It must lie in the address's subnet. |
| `dns` | with a CIDR | DNS servers for a fixed address. |

```yaml
gw:
  kind: gateway
  version: "1"
  size: c1-m1
  outside: {address: 198.51.100.50/24, gateway: 198.51.100.1, dns: [198.51.100.1]}
```

`gateway` and `dns` are ignored with `dhcp`.
`olab up` refuses a fixed address whose subnet overlaps the internal block, or that falls in the provider mgmt `range`, naming `components.<gateway>.outside.address`.
It may fall in the provider mgmt `cidr`.
Inside the provider mgmt `cidr` it also refuses the network and broadcast addresses, the mgmt `gateway` and any mgmt `dns` server.
DHCP leases in the provider mgmt `cidr` are accepted.

The gateway needs a provider `outside` network, see the config example.
`olab up` refuses the spec when the provider has none.
The outside network must give the gateway internet access, for apt, the guest agent and image pulls.

A spec with a gateway gets an isolated mgmt network.
olab takes a /24 and a VLAN for it from `internal.cidr` and `internal.vlan_range`.
The gateway is its `.1`, and every other VM uses it as default gateway and only nameserver.

Before, in 0.6.0, `outside` sat on the monitor:

```yaml
monitor:
  kind: monitoring
  version: "1"
  size: c2-m4
  networks: [db, msgbus]
  outside: {address: 198.51.100.50/24, gateway: 198.51.100.1, dns: [198.51.100.1]}
```

After, in 0.7.0, it sits on a gateway:

```yaml
monitor:
  kind: monitoring
  version: "1"
  size: c2-m4
  networks: [db, msgbus]
gw:
  kind: gateway
  version: "1"
  size: c1-m1
  outside: {address: 198.51.100.50/24, gateway: 198.51.100.1, dns: [198.51.100.1]}
```

### Wiring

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
- `kafka` gets `kafka_server_properties`, the collection's single-broker defaults with `advertised.listeners` set to its address on the network its clients use.
  A broker advertises one address, so every core and minion that uses it must share one network with it; otherwise it is an error.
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
With a monitoring VM, Core and Minion get `opennms_core_jmx_exporter_port` and `opennms_minion_jmx_exporter_port` set to 9299, independent of `profiling`.
Prometheus scrapes them over `mgmt` as the `jmx` job, labelled `app=core` or `app=minion`.
Spec `vars` still win.

Database passwords are generated once per deployment and passed to every play.

### Sizes

A size name has the form `c<cores>-m<GiB>[-d<GiB>]`, for example `c2-m4`, `c4-m16` or `c16-m48-d120`.
`c` is the vCPU count, from 1 to 64.
`m` is the memory in GiB, from 1 to 512.
`d` is the root disk in GiB, from 1 to 2048.
Without `-d` the kind's default disk applies, 40 GiB for `opennms-core` and 20 GiB otherwise.
Any other spelling is an error, including the former tier names such as `small` or `xlarge`.

### Networks

Every VM gets the management network `mgmt` as its first NIC.
Do not list `mgmt`, it is an error.
Internal networks come from a fixed list, each named after the traffic it carries, so a capture on one network shows one conversation.
A name may appear once per component.

| Network | Carries |
| --- | --- |
| `db` | Core to PostgreSQL. |
| `msgbus` | Core and Minion to Kafka. |
| `sim` | Core or Minion to the simulated devices behind nl6. |
| `es` | Core to Elasticsearch, for flows. |
| `metrics` | Core to Mimir or VictoriaMetrics, over remote_write. |

Any other name is an error.

Internal networks belong to one deployment and are isolated from everything else.
Internal network *k* in order of first appearance in the spec, counting from 0, gets `198.18.<k>.0/24`.
Node *i* in spec order, counting `count` expansions from 0, gets host address `.10+i` on every internal network it joins.
On Proxmox an internal network is a VLAN on the configured internal bridge.
On KVM it is an isolated libvirt network.
On VMware vSphere it is a port group on the configured distributed switch, tagged with a VLAN from `internal.vlan_range`.

The NIC order is `mgmt`, then the internal networks in the order listed, then `outside` last on a gateway.
The gateway's default route goes out the `outside` NIC and its `mgmt` NIC has no gateway.
Its DNS servers come from DHCP or from the spec's `dns`.
Every other VM in a gateway lab has the gateway's mgmt address as default gateway and only nameserver.

Guests name NIC *n* (0 is `mgmt`) `ens{18+n}` on Proxmox, `enp{n+1}s0` on KVM and `ens{160+32n}` on vSphere (`ens160`, `ens192`, `ens224`).
On vSphere, cloud-init renames each NIC to that name by its MAC, so the names hold for a template whose own controllers take a PCI slot from the NICs.

### Routes

| Field | Required | Type | Meaning |
| --- | --- | --- | --- |
| `via` | yes | string | Instance whose first VM is the next hop. |
| `to` | no | CIDR | Destination network. Default: the routed network of the `via` instance. |

The next hop is the `via` instance's address on the first internal network both components share.
It is an error if they share none.
An `nl6` instance routes `nl6_sim_network`, `10.42.0.0/16` unless its `vars` change it.
The `labmonkeys.nl6` role installs the native package and has no `nl6_sim_network` variable.
The name is an olab-side knob only.
Setting it in the nl6 component's `vars` changes Core's route and the `sim_network` in the endpoints file, not nl6 itself.
The devices you create (`start_ip`) must fall inside that network.
Other kinds have no routed network, so a route via them needs `to`.

## External hosts

External hosts are added to the Ansible inventory and to the endpoints file.
olab never creates or destroys them.
The key of each entry is the inventory host name.

| Field | Required | Type | Meaning |
| --- | --- | --- | --- |
| `address` | yes | string | Address Ansible connects to. |
| `user` | yes | string | SSH user. |
| `groups` | no | list of strings | Inventory groups the host joins. Default none. |
| `vars` | no | mapping | Host variables. Default none. |

In a gateway lab, olab connects to the gateway directly on its outside address and to every other lab VM through it.
The endpoints file then has `jump_host: olab@<outside>` and an `outside` key on the gateway host.
External hosts in a gateway lab keep the provider `jump_host`.
A vSphere provider without `jump_host` refuses a spec with external hosts.
Lab VMs reach them through NAT with the gateway's outside address as source, and they cannot reach lab VMs.
In a gateway lab the `urls` map sits on the gateway component, and every URL is on the gateway's outside address.
In a routed lab with a monitor, the `urls` map sits on the monitor component, with URLs on its mgmt address.
In a lab with neither, the `urls` map sits on the first `opennms-core` component and holds only `opennms`, as `https://<mgmt>:8443/opennms/`.
`urls` has `grafana`, `prometheus` and `pyroscope` when the lab has a monitor, and `opennms`, `nl6`, `kafka` and `pgadmin` when the lab has them.
`logins` sits on the monitor in both cases and gives the Grafana user `admin` and, when the lab has PostgreSQL, the pgAdmin user `admin@olab.lab`.
Their passwords `grafana_admin_password` and `pgadmin_admin_password` are in `secrets.json`.
Prometheus, Pyroscope and Kafbat have no login.
Prometheus has its remote-write receiver on, and Kafbat is read-write.
OpenNMS uses `admin`/`admin`.
In a gateway lab, the outside network must be one you trust.
Only tcp 22, 80 and 443 reach the gateway from the outside network, plus established traffic, ICMP and DHCP.
Every web tool is behind Traefik with a self-signed certificate.

olab reaches an external host through the same jump host and SSH key as its own VMs.

## Post-deploy playbooks

`post_deploy` lists playbook paths relative to the spec file.
`olab up` checks that each exists before it creates anything.
After the olab deployment finishes, it runs each playbook in order against the same inventory.
Each run gets the generated secrets and `olab_endpoints_file`, the path of the deployment's `endpoints.json`.
With the wrapper, keep the playbooks below the directory you run olab from.
