---
slug: /
sidebar_position: 1
---

# olab

olab brings OpenNMS labs up on a hypervisor you already run and tears them down again.
A lab is a small YAML spec that names the components, their versions, their sizes and their networks.
olab creates the VMs with OpenTofu and configures them with Ansible.
It then writes an endpoints file that tells you where everything is.

## Pick your hypervisor

Each quickstart takes you from nothing to a running first lab.

- [KVM](quickstart/kvm.md)
- [Proxmox VE](quickstart/proxmox.md)
- [vSphere (vCenter)](quickstart/vsphere.md)

## After the first lab

- [Build your own lab](build-your-own-lab/catalog.md) starts from the catalog of ready-made specs.
- The [reference](reference/commands/index.md) covers every command, the config file, the privileges olab needs and the lab spec.
- [Operations](operations/pin-the-version.md) covers pinning the olab version, upgrade notes and known limitations.
