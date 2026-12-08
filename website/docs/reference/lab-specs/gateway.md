---
sidebar_position: 4
---

# Gateway

A `gateway` component puts the lab on an isolated mgmt network and is its one way in and out.
It has the [component fields](components.md) and one more.
[Add a gateway](../../build-your-own-lab/gateway.md) walks through using one.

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
  resources:
    cpu: 1
    memory: 1Gi
  outside: {address: 198.51.100.50/24, gateway: 198.51.100.1, dns: [198.51.100.1]}
```

`gateway` and `dns` are ignored with `dhcp`.
`olab up` refuses a fixed address whose subnet overlaps the internal block, or that falls in the provider mgmt `range`, naming `components.<gateway>.outside.address`.
It may fall in the provider mgmt `cidr`.
Inside the provider mgmt `cidr` it also refuses the network and broadcast addresses, the mgmt `gateway` and any mgmt `dns` server.
DHCP leases in the provider mgmt `cidr` are accepted.

The gateway needs an `outside` network in the [provider config](../configuration/config-file.md).
`olab up` refuses the spec when the provider has none.
The outside network must give the gateway internet access, for apt, the guest agent and image pulls.

A spec with a gateway gets an isolated mgmt network.
olab takes a /24 and a VLAN for it from `internal.cidr` and `internal.vlan_range`.
The gateway is its `.1`, and every other VM uses it as default gateway and only nameserver.

In a gateway lab, olab connects to the gateway directly on its outside address and to every other lab VM through it.
The outside network must be one you trust.
Only tcp 22, 80 and 443 reach the gateway from the outside network, plus established traffic, ICMP and DHCP.

In olab 0.6.0 `outside` sat on the monitor, see the [upgrade notes](../../operations/upgrade-notes.md).
