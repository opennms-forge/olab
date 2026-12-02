---
sidebar_position: 6
---

# External hosts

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

In a lab with a [gateway](gateway.md), the lab VMs use the gateway as their jump host.
External hosts in a gateway lab keep the provider `jump_host`.
A vSphere provider without `jump_host` refuses a spec with external hosts.
Lab VMs reach them through NAT with the gateway's outside address as source, and they cannot reach lab VMs.
