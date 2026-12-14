---
sidebar_position: 3
---

# Add a gateway

A spec may hold one component of kind `gateway`.
It is the way into and out of the lab.
It has an outside NIC, NAT for the lab, the SSH jump host, the outside firewall and a Traefik reverse proxy that serves the lab over HTTPS.
A gateway has no `networks`.
It sits on the lab's mgmt network and its outside network only.

Use one when the lab must not sit on your mgmt network, or when the lab's web apps should answer on one address.
[`core-kafka-gateway`](catalog.md#core-kafka-gateway) in the catalog is a whole lab with one.

## What changes in the lab

A lab with a gateway does not use the provider's mgmt network.
It gets its own, and the [gateway fields](../reference/lab-specs/gateway.md) say how olab builds it.
Nothing outside the lab sits on the lab's mgmt network.
A lab without a gateway keeps the routed mgmt network and the provider `jump_host`.

The gateway routes the lab from its first boot.
Cloud-init sets up IP forwarding, NAT and the DNS stub before Ansible runs.
`olab up` applies the gateway first and waits until cloud-init is done and `olab-gateway.service` is active.
Then it applies the other components.

Adding or removing a gateway on a running lab needs `olab down` first.

## 1. Name the outside network

The gateway has one extra NIC, last in order, on a network of yours.
Name it in the provider config:

```yaml
providers:
  proxmox:
    outside: {bridge: vmbr2, vlan: 20}   # KVM: {bridge: br1} or {network: name}; vSphere: {portgroup: PG-LAB-OUT}
```

The [gateway fields](../reference/lab-specs/gateway.md) say what the outside network must offer and what reaches the gateway from it.
The outside network may be the provider's mgmt network itself.

## 2. Add the component

The spec says how the gateway gets its address, with `address: dhcp` or a CIDR plus `gateway` and `dns`.

```yaml
gw:
  kind: gateway
  version: "1"
  resources:
    cpu: 1
    memory: 1Gi
  outside: {address: dhcp}
```

olab learns a DHCP address after `tofu apply` and looks it up again on every `olab up`.
`address: dhcp` needs a DHCP server on the outside network.
On vSphere without one, `olab up` stops after 5 minutes with an error that names the missing lease.
Give the gateway a fixed address with `gateway` and `dns` on such a network.
The [gateway fields](../reference/lab-specs/gateway.md) list the rules for a fixed address and what the firewall lets in.
The gateway also hardens sshd.

## 3. Open the lab

The gateway's Traefik is the lab's HTTPS entry, with a self-signed certificate.
It routes `/opennms` and nl6 itself.
When the lab has a monitoring VM, it forwards `/grafana`, `/prometheus` and `/pyroscope` to the monitor's Traefik.
It also forwards `/kafka` when the lab has Kafka and `/pgadmin` when the lab has PostgreSQL.
Nothing is forwarded from the outside network into the lab.

`olab up` prints the gateway's outside address and one URL per line, all on that address.
The [endpoints file](../reference/commands/endpoints.md#the-endpoints-file) has the same URLs and says where the logins are.
SSH to a lab VM goes through the gateway, and [`olab web`](../reference/commands/web.md) shows the command for each VM.

External hosts work with a limit in a gateway lab, see [external hosts](../reference/lab-specs/external-hosts.md).
