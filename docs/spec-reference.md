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
  nl6: {kind: nl6, version: "0.37.0", size: c2-m4, networks: [sim]}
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
| `kind` | yes | string | What the VM runs. One of `postgresql`, `opennms-core`, `nl6`. |
| `version` | yes | string | Version handed to the role. Quote it, so `18` stays a string. |
| `size` | yes | string | Size name, see below. |
| `count` | no | integer >= 1 | Number of identical VMs. Default `1`. |
| `networks` | no | list of strings | Internal networks the VM joins, in NIC order. Default none. |
| `routes` | no | list of routes | Static routes on the VM. Default none. |
| `vars` | no | mapping | Variables passed to the role. They win over what olab sets. |

### Kinds

| Kind | Inventory group | Role | `version` sets | Default disk | Ports in endpoints |
| --- | --- | --- | --- | --- | --- |
| `postgresql` | `database` | `indigo423.opennms.stub_pgsql` | `pg_version` | 20 GiB | `postgresql` 5432 |
| `opennms-core` | `core` | `indigo423.opennms.opennms_core` | `opennms_version` | 40 GiB | `web` 8980 |
| `nl6` | `net_sim` | `labmonkeys.nl6.nl6` | `nl6_version` | 20 GiB | `api` 8080 |

olab sets these role variables from the spec, unless `vars` sets them:

- `opennms-core` gets `opennms_datasource_db_host`, the address of the one `postgresql` component on a network both share.
  It is an error if there is not exactly one such component, or if it has a `count` above 1.
  Set `opennms_datasource_db_host` in the core's `vars` to point at a database olab does not manage.
- `postgresql` gets `postgres_listen_addresses: "*"` and `postgres_hba_permissions_v4` set to the CIDR of the network it shares with the core.
- `nl6` gets `nl6_net_interface`, its NIC on the network a routing component shares with it.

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
A network name matches `^[a-z][a-z0-9-]{0,14}$` and may appear once per component.

Internal networks belong to one deployment and are isolated from everything else.
Internal network *k* in order of first appearance in the spec, counting from 0, gets `198.18.<k>.0/24`.
Node *i* in spec order, counting `count` expansions from 0, gets host address `.10+i` on every internal network it joins.
On Proxmox an internal network is a VLAN on the configured internal bridge.
On KVM it is an isolated libvirt network.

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

olab reaches an external host through the same jump host and SSH key as its own VMs.

## Post-deploy playbooks

`post_deploy` lists playbook paths relative to the spec file.
`olab up` checks that each exists before it creates anything.
After the olab deployment finishes, it runs each playbook in order against the same inventory.
Each run gets the generated secrets and `olab_endpoints_file`, the path of the deployment's `endpoints.json`.
With the wrapper, keep the playbooks below the directory you run olab from.
