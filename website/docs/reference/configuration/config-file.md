---
sidebar_position: 1
---

# Config file

olab reads `~/.config/olab/config.yml`.
The [setup wizard](../commands/web.md#the-setup-wizard) writes it for you.
To write it by hand, copy the blocks on this page and keep only the provider you use.
olab rejects a key this page does not list.

## Common keys

```yaml
ssh_public_key: ~/.ssh/id_ed25519.pub
ssh_private_key: ~/.ssh/id_ed25519
default_provider: proxmox
```

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `ssh_public_key` | path | yes, unless `compose` is the only provider | | The public key olab puts on every VM. Absolute, or starting with `~/`. |
| `ssh_private_key` | path | yes, unless `compose` is the only provider | | The matching private key, with the same path rule. It has no passphrase, because the olab container has no ssh-agent. |
| `default_provider` | `proxmox`, `kvm`, `vmware` or `compose` | no | | The provider a command uses without `--provider`. Without it, `up`, `check` and `prepare` need `--provider`. |
| `providers` | map | yes | | One block per provider, described below. At least one. |

Every VM provider has a `mgmt` network with internet access.
The lab VMs get their mgmt address from `mgmt.range`.

## Proxmox VE

```yaml
providers:
  proxmox:
    endpoint: https://pve.example.net:8006/
    api_token_env: PROXMOX_VE_API_TOKEN
    insecure: false
    node: pve
    jump_host: root@pve.example.net
    storage: local-lvm
    snippets_datastore: local
    template_vm_id: 9100
    vm_id_range: "7000-7999"
    mgmt: {bridge: vmbr0, vlan: null, cidr: 192.0.2.0/24, gateway: 192.0.2.1, dns: [192.0.2.1], range: "192.0.2.100-192.0.2.199"}
    internal: {bridge: vmbr1, vlan_range: "3000-3099", cidr: 198.18.0.0/16}
```

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `endpoint` | URL | yes | | The Proxmox VE API. |
| `api_token_env` | variable name | yes | | The environment variable that holds the API token. The config never holds the token itself. The token needs the [Proxmox VE privileges](proxmox-privileges.md). |
| `insecure` | boolean | no | `false` | Accept a TLS certificate that cannot be verified. |
| `node` | string | yes | | The node the lab VMs run on. |
| `jump_host` | `user@host` | yes | | SSH access to that node. olab reaches the lab VMs through it. It must be the node named in `node`: the template is built where `olab prepare` connects, and clones use local storage. |
| `storage` | string | yes | | The storage for the VM disks. |
| `snippets_datastore` | string | yes | | A storage that allows snippets, for the cloud-init files. |
| `template_vm_id` | integer or null | no | | The id of the template VM. `olab prepare` prints it. `olab up` refuses to run without it. |
| `vm_id_range` | `first-last` | yes | | The range olab takes VM ids from. |
| `mgmt.bridge` | string | yes | | The bridge of the mgmt network. |
| `mgmt.vlan` | integer or null | no | untagged | The VLAN tag of the mgmt network on that bridge, 1 to 4094. |
| `mgmt.cidr` | CIDR | yes | | The mgmt network. |
| `mgmt.gateway` | address | yes | | Its default gateway. |
| `mgmt.dns` | list of addresses | yes | | The DNS servers the VMs use. |
| `mgmt.range` | `first-last` | yes | | The addresses olab may hand out to lab VMs. |
| `internal.bridge` | string | yes | | The bridge that carries the lab networks. |
| `internal.vlan_range` | `first-last` | yes | | The VLANs olab may use on it, one per lab network. |
| `internal.cidr` | CIDR | no | `198.18.0.0/16` | The block the lab networks are cut from, see [Internal lab networks](#internal-lab-networks). |

The `outside` block is optional.
It is the network a gateway uses to reach the outside, and a spec with a gateway needs it.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `outside.bridge` | string | yes | | The bridge of the outside network. |
| `outside.vlan` | integer or null | no | untagged | Its VLAN tag on that bridge. |

The `numa` list is optional.
It pins each VM to one host NUMA node.
The position in the list is the host node id.
[Pin VMs to NUMA nodes](../../build-your-own-lab/numa-placement.md) explains how olab uses it.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `numa[].cpus` | string | yes | | The host CPUs of the node, such as `0-3`. |
| `numa[].memory_gib` | integer | yes | | The memory of the node in GiB. |

## KVM

```yaml
providers:
  kvm:
    uri: qemu+ssh://root@kvm.example.net/system
    jump_host: root@kvm.example.net
    storage_pool: default
    mgmt: {bridge: br0, cidr: 198.51.100.0/24, gateway: 198.51.100.1, dns: [198.51.100.1], range: "198.51.100.100-198.51.100.199"}
    internal: {cidr: 198.18.0.0/16}
```

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `uri` | libvirt URI | yes | | The libvirt connection, `qemu+ssh://user@host/system`. |
| `jump_host` | `user@host` | yes | | SSH access to the KVM host. olab reaches the lab VMs through it. |
| `storage_pool` | string | yes | | The libvirt storage pool for the base image and the VM disks. It must be a directory pool: type `dir`, `fs` or `netfs`. |
| `mgmt.bridge` | string | one of the two | | A Linux bridge on the host that is the mgmt network. |
| `mgmt.network` | string | one of the two | | A libvirt network that is the mgmt network. `olab prepare --provider kvm` creates one that does not exist yet as a NAT network, with the `cidr` and `gateway` from the config. |
| `mgmt.cidr` | CIDR | yes | | The mgmt network. |
| `mgmt.gateway` | address | yes | | Its default gateway. |
| `mgmt.dns` | list of addresses | yes | | The DNS servers the VMs use. |
| `mgmt.range` | `first-last` | yes | | The addresses olab may hand out to lab VMs. |
| `internal.cidr` | CIDR | no | `198.18.0.0/16` | The block the lab networks are cut from, see [Internal lab networks](#internal-lab-networks). |

Set exactly one of `mgmt.bridge` and `mgmt.network`.
The lab networks are libvirt networks that olab creates, so `internal` has no bridge and no VLAN range.

The `outside` block is optional, for a gateway.
Set exactly one of its two keys.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `outside.bridge` | string | one of the two | | A Linux bridge on the host. |
| `outside.network` | string | one of the two | | A libvirt network. |

The `numa` list is optional and works as on Proxmox VE.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `numa[].cpus` | string | yes | | The host CPUs of the node, such as `0-3`. |
| `numa[].memory_gib` | integer | yes | | The memory of the node in GiB. |

## vSphere

```yaml
providers:
  vmware:
    server: vcenter.example.net
    user: olab@vsphere.local
    password_env: VSPHERE_PASSWORD
    insecure: false
    datacenter: dc1
    cluster: cluster1
    datastore: datastore1
    folder: olab
    host: null
    template: olab-ubuntu-26.04-20260927
    jump_host: olab@jump.example.net
    mgmt: {portgroup: PG-LAB-MGMT, cidr: 203.0.113.0/24, gateway: 203.0.113.1, dns: [203.0.113.1], range: "203.0.113.100-203.0.113.199"}
    internal: {switch: DSwitch-Lab, vlan_range: "3000-3099", cidr: 198.18.0.0/16}
```

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `server` | host name | yes | | The vCenter server. |
| `user` | string | yes | | The vCenter user. It needs the [vSphere privileges](vsphere-privileges.md). |
| `password_env` | variable name | yes | | The environment variable that holds the password. The config never holds the password itself. |
| `insecure` | boolean | no | `false` | Accept a TLS certificate that cannot be verified. |
| `datacenter` | string | yes | | The datacenter. |
| `cluster` | string | yes | | The cluster the lab VMs run on. |
| `datastore` | string | yes | | The datastore for the VM disks. |
| `folder` | string | yes | | The VM folder. `olab prepare --provider vmware` creates it. |
| `host` | string or null | no | DRS places the VMs | An ESXi host name. Leave it unset on a cluster with DRS. Set it to keep each lab on one host when the uplinks do not trunk every VLAN in `internal.vlan_range`. |
| `template` | string or null | no | | The name of the template. `olab prepare --provider vmware` prints it. `olab up` refuses to run without it. |
| `jump_host` | `user@host` | no | | A host of yours on the mgmt network. olab reaches the lab VMs through it. Labs without a gateway and labs with external hosts need it, and `olab up` refuses such a spec without it. |
| `mgmt.portgroup` | string | yes | | The distributed port group of the mgmt network. |
| `mgmt.cidr` | CIDR | yes | | The mgmt network. |
| `mgmt.gateway` | address | yes | | Its default gateway. |
| `mgmt.dns` | list of addresses | yes | | The DNS servers the VMs use. |
| `mgmt.range` | `first-last` | yes | | The addresses olab may hand out to lab VMs. |
| `internal.switch` | string | yes | | The distributed switch olab creates the lab port groups on. |
| `internal.vlan_range` | `first-last` | yes | | The VLANs olab may use on it, one per lab network. |
| `internal.cidr` | CIDR | no | `198.18.0.0/16` | The block the lab networks are cut from, see [Internal lab networks](#internal-lab-networks). |

The `outside` block is optional, for a gateway.

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `outside.portgroup` | string | yes | | The distributed port group of the outside network. |

vSphere has no `numa` list.

## Compose

```yaml
providers:
  compose:
    internal:
      cidr: 198.18.0.0/16
```

| Key | Type | Required | Default | Meaning |
|---|---|---|---|---|
| `internal.cidr` | CIDR | no | `198.18.0.0/16` | The block the lab networks are cut from, see [Internal lab networks](#internal-lab-networks). |

The `compose` block may be empty, `compose: {}`.
Compose labs run on the local container engine, so the block has no host, no `mgmt` network and no `numa` list.
olab skips a `/24` that a network on the engine already uses.
The [Compose quickstart](../../quickstart/compose.md) shows the whole config.

## Internal lab networks

Internal lab networks get their addresses from `internal.cidr`, which defaults to `198.18.0.0/16`.
Each lab network takes the next `/24` of that block, so the first one is `198.18.0.0/24`.
Set a different block when `198.18.0.0/16` already exists on your network.
It must be a `/24` or shorter.
`olab up` refuses a lab network that overlaps `mgmt.cidr` or holds a mgmt DNS server.
A changed block applies to new labs only.
Run `olab down` and `olab up` to move a lab that already exists.
