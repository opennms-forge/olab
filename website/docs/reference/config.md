---
sidebar_position: 1
---

# Config reference

olab reads `~/.config/olab/config.yml`.
The [setup wizard](setup-wizard.md) writes it for you.
To write it by hand, start from `docs/config.example.yml` in the repository and keep only the provider you use.

## Common keys

```yaml
ssh_public_key: ~/.ssh/id_ed25519.pub
ssh_private_key: ~/.ssh/id_ed25519
default_provider: proxmox
```

- `ssh_public_key` and `ssh_private_key` are absolute paths or start with `~/`.
  The key has no passphrase, because the olab container has no ssh-agent.
- `default_provider` is the provider a command uses without `--provider`: `proxmox`, `kvm` or `vmware`.

Every provider has a `mgmt` network with internet access.
`mgmt.range` is the address range olab may hand out to lab VMs.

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

- `api_token_env` names the environment variable that holds the API token.
  The config never holds the token itself.
  The token needs the [Proxmox VE privileges](proxmox-privileges.md).
- `template_vm_id` is the id `olab prepare` prints.
- `vm_id_range` is the range olab takes VM ids from.
- `internal.bridge` carries the lab networks, one VLAN from `internal.vlan_range` per network.
- `outside: {bridge: vmbr2, vlan: 20}` is optional.
  It is the network a gateway uses to reach the outside.
- `numa` is optional and pins VMs to host NUMA nodes.
  `olab prepare` prints the lines to copy.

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

- `mgmt` names either a Linux bridge on the host with `bridge`, or a libvirt network with `network`.
  `olab prepare --provider kvm` creates a libvirt network that does not exist yet as a NAT network, with the `cidr` and `gateway` from the config.
- `outside: {bridge: br1}` or `outside: {network: name}` is optional, for a gateway.
- `numa` is optional and works as on Proxmox VE.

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

- `password_env` names the environment variable that holds the vCenter password.
  The config never holds the password itself.
  The user needs the [vSphere privileges](vsphere-privileges.md).
- `folder` is the VM folder.
  `olab prepare --provider vmware` creates it.
- `host` is an ESXi host name.
  Leave it unset on a cluster with DRS.
  Set it to keep each lab on one host when the uplinks do not trunk every VLAN in `internal.vlan_range`.
- `template` is the name `olab prepare --provider vmware` prints.
- `jump_host` is optional.
  It is a host of yours on the mgmt network, and olab reaches the lab VMs through it.
  Labs without a gateway and labs with external hosts need it.
  Without it, `olab up` refuses such a spec.
- `internal.switch` is the distributed switch olab creates the lab port groups on.
- `outside: {portgroup: PG-LAB-OUT}` is optional, for a gateway.

## Internal lab networks

Internal lab networks get their addresses from `internal.cidr`, which defaults to `198.18.0.0/16`.
Each lab network takes the next `/24` of that block, so the first one is `198.18.0.0/24`.
Set a different block when `198.18.0.0/16` already exists on your network.
It must be a `/24` or shorter.
`olab up` refuses a lab network that overlaps `mgmt.cidr` or holds a mgmt DNS server.
A changed block applies to new labs only.
Run `olab down` and `olab up` to move a lab that already exists.
