---
sidebar_position: 3
---

# Prepare

`olab prepare` readies a hypervisor once.
It reads the saved config, so it runs after the [setup wizard](setup-wizard.md) has saved it.
On every hypervisor it starts from the pinned Ubuntu 26.04 cloud image.

## Proxmox VE

```sh
olab prepare
```

It downloads the image to the node, creates a VM template from it and prints the template id.
Put that id into the config as `providers.proxmox.template_vm_id`, or let Check template in the wizard do it.
It never changes the node's networking, so the bridges in the config must already exist.

## KVM

```sh
olab prepare --provider kvm
```

It downloads the image into the storage pool.
It creates the `mgmt.network` libvirt network as NAT when you set one and it does not exist yet.
When olab creates it, its bridge is named `olab` plus 7 hex digits of the SHA-1 of the network name, so `ip link` shows it as olab's.
A network that already exists keeps its bridge.

## vSphere

```sh
olab prepare --provider vmware
```

It runs from your machine against vCenter.
It creates the VM folder and deploys the image as an OVA.
It removes the OVA's vApp configuration so clones read cloud-init from guestinfo.
It then marks the VM as a template and prints its name.
Put that name into the config as `providers.vmware.template`, or let Check template in the wizard do it.
