---
sidebar_position: 3
---

# Networks and routes

## Networks

Every VM gets the management network `mgmt` as its first NIC.
Do not list `mgmt`, it is an error.
Internal networks come from a fixed list, each named after the traffic it carries, so a capture on one network shows one conversation.
A name may appear once per component.

| Network | Carries |
| --- | --- |
| `db` | Core to PostgreSQL. |
| `msgbus` | Core, Minion and Sentinel to Kafka. |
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

## Routes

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
