---
sidebar_position: 5
---

# olab prepare

`olab prepare` readies a hypervisor once, before the first lab.

## Synopsis

```
olab prepare [--provider <name>]
```

## Options

| Option | Required | Default | Meaning |
|---|---|---|---|
| `--provider` | no | `default_provider` from the config | The provider to prepare: `proxmox`, `kvm`, `vmware` or `compose`. |

## What it does

It reads the saved config, so it runs after the [setup wizard](web.md#the-setup-wizard) has saved it.
On every hypervisor it starts from the pinned Ubuntu 26.04 cloud image.
It runs an Ansible playbook, and running it again changes nothing that is already in place.

### Proxmox VE

It connects to the node over SSH, as `jump_host` names it.
It downloads the image to the node, creates a VM template from it and prints the template id.
Put that id into the config as `providers.proxmox.template_vm_id`, or let Check template in the wizard do it.
It never changes the node's networking, so the bridges in the config must already exist.

### KVM

It connects to the host over SSH, as `jump_host` names it.
It downloads the image into the storage pool.
It creates the `mgmt.network` libvirt network as NAT when you set one and it does not exist yet.
When olab creates it, its bridge is named `olab` plus 7 hex digits of the SHA-1 of the network name, so `ip link` shows it as olab's.
A network that already exists keeps its bridge.

### vSphere

It runs from your machine against vCenter and needs no SSH.
It reads the password from the variable named in `password_env`.
It creates the VM folder and deploys the image as an OVA.
It removes the OVA's vApp configuration so clones read cloud-init from guestinfo.
It then marks the VM as a template and prints its name.
Put that name into the config as `providers.vmware.template`, or let Check template in the wizard do it.

### Compose

A Compose lab needs no preparation.
`olab prepare --provider compose` prints that and exits 0.

## Exit codes

It exits 1 when the playbook fails and 2 when the config cannot be loaded.

## Examples

```sh
olab prepare
olab prepare --provider kvm
olab prepare --provider vmware
```

## See also

- [`olab check`](check.md) tells you whether the host is ready.
