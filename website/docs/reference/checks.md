---
sidebar_position: 4
---

# Checks

`olab check` checks the config against the host without bringing anything up.

```sh
olab check
```

It prints one line per check: `ok`, `warn` or `FAIL`, then the config key and a message.
It exits 1 when a check fails.
A warning, such as an address in the mgmt range that answers ping, does not fail it.

`olab up` runs the same deterministic checks every time before it creates anything.
It leaves out the ping sweep and the VM id listing, which only warn.
On a failure it stops with an error that names the config key to fix:

```
olab: error: providers.proxmox.node: check failed: node pve not found, the host has pve1
```

## Proxmox VE

The gate checks that the API token works and holds every privilege olab needs.
It then checks SSH to the jump host and to the node, the node, the storage and the snippets datastore.
It then checks the bridges and the template VM.
A missing template fails it with a hint to run `olab prepare`.

## KVM

The checks run over SSH to the jump host.
The gate checks that SSH works, that `virsh` answers and that `/dev/kvm` exists.
It then checks that the storage pool exists and is active, and that the mgmt bridge or active libvirt network exists.
It checks the outside bridge or network the same way when one is set, and that the base image is in the pool.
It tests a bridge under `/sys/class/net`, so it needs no iproute2.
A missing mgmt network or base image fails it with a hint to run `olab prepare --provider kvm`.

## vSphere

The gate checks that SSH to the jump host works, or that the private key exists when no jump host is set.
It then checks that the vSphere API answers, that the login works, and that the datacenter, cluster and datastore exist.
It then checks that the ESXi host is in the cluster when `host` is set, and that the distributed switch and the mgmt port group exist.
It checks the outside port group when one is set, the VM folder and the template.
A missing folder or template fails it with a hint to run `olab prepare --provider vmware`.
So does a template that is still a plain VM.
The password comes from the variable named in `password_env`.
