---
sidebar_position: 5
---

# Pin VMs to NUMA nodes

Use this on a multi-socket host when you want repeatable benchmark runs.
olab then pins each VM to the CPUs and memory of one host NUMA node.
It works on Proxmox VE and KVM.

## Describe the host

Add a `numa` list to the provider config, one entry per host node:

```yaml
providers:
  proxmox:
    numa:
      - {cpus: "0-3", memory_gib: 32}
      - {cpus: "4-7", memory_gib: 32}
```

`olab prepare` prints the lines to copy from the host.
The [config reference](../reference/configuration/config-file.md) describes the two keys.

## How olab places the VMs

The VMs of a lab spread over the nodes.
A node whose free memory still fits the VM is preferred, then the node with the most free vCPUs.
Labs already up on the same host count against the nodes they use.
A VM with more vCPUs or memory than one node is refused before anything is created.
`olab up` and `olab show` print a `numa node` line per VM.

Placement is fixed at the first `olab up`.
A changed `numa` list does nothing to a lab that is up.
Run `olab down` and `olab up` to place it again.

## How the pinning is applied

On KVM the pinning is part of the domain definition.
On Proxmox VE the VM's memory is bound to the node by its guest NUMA topology, and `olab up` pins the vCPU threads from the host with `taskset` over the jump host after the VMs are created, because Proxmox VE accepts its own `affinity` option only from `root@pam` with a password.
That pinning is not in the VM config: a VM stopped and started from the Proxmox VE side runs unpinned until the next `olab up`, which pins it again.
