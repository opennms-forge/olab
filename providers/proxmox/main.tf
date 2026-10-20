# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

provider "proxmox" {
  endpoint  = var.proxmox_endpoint
  api_token = var.proxmox_api_token
  insecure  = var.proxmox_insecure

  ssh {
    # olab runs tofu in a container without an ssh-agent. Only the private key is mounted.
    agent       = false
    username    = var.proxmox_ssh_username
    private_key = file(var.proxmox_ssh_private_key)
  }
}

locals {
  user_data = {
    for key, n in var.nodes : key => join("\n", ["#cloud-config", yamlencode({
      hostname         = n.hostname
      manage_etc_hosts = true
      users = [{
        name                = var.admin_user
        shell               = "/bin/bash"
        sudo                = "ALL=(ALL) NOPASSWD:ALL"
        lock_passwd         = true
        ssh_authorized_keys = [var.ssh_public_key]
      }]
      # The provider waits for the guest agent to report addresses.
      package_update = true
      packages       = ["qemu-guest-agent"]
      runcmd         = [["systemctl", "enable", "--now", "qemu-guest-agent"]]
    })])
  }

  # Netplan v2, matched by NIC name. The default route and DNS go on mgmt only.
  # Each extra route goes on the NIC whose network holds its next hop.
  nic_routes = {
    for key, n in var.nodes : key => {
      for nic in n.nics : nic.name => concat(
        nic.gateway == null ? [] : [{ to = "default", via = nic.gateway }],
        [for r in n.routes : r if cidrcontains("${nic.address}/${nic.prefix}", r.via)],
      )
    }
  }

  network_data = {
    for key, n in var.nodes : key => yamlencode({
      version = 2
      ethernets = {
        for nic in n.nics : nic.name => merge(
          {
            match     = { name = nic.name }
            addresses = ["${nic.address}/${nic.prefix}"]
            dhcp4     = false
          },
          nic.gateway == null ? {} : { nameservers = { addresses = n.dns } },
          length(local.nic_routes[key][nic.name]) == 0 ? {} : { routes = local.nic_routes[key][nic.name] },
        )
      }
    })
  }
}

# The Proxmox API does not accept snippets over HTTP. The provider uploads them
# over SSH, which is why the provider block has an ssh stanza and why
# snippets_datastore must be file-based.
resource "proxmox_virtual_environment_file" "user_data" {
  for_each = var.nodes

  content_type = "snippets"
  datastore_id = var.snippets_datastore
  node_name    = var.proxmox_node

  source_raw {
    file_name = "${each.value.hostname}-user-data.yaml"
    data      = local.user_data[each.key]
  }
}

resource "proxmox_virtual_environment_file" "network_data" {
  for_each = var.nodes

  content_type = "snippets"
  datastore_id = var.snippets_datastore
  node_name    = var.proxmox_node

  source_raw {
    file_name = "${each.value.hostname}-network-config.yaml"
    data      = local.network_data[each.key]
  }
}

resource "proxmox_virtual_environment_vm" "vm" {
  for_each = var.nodes

  name      = each.value.hostname
  node_name = var.proxmox_node
  vm_id     = each.value.vm_id
  tags      = ["olab", var.deployment]

  # Guest NIC names depend on the machine type. With pc (i440fx) virtio NICs
  # come up as ens18, ens19, ens20 in device order; q35 (PCIe) names them
  # enp6s18, enp6s19, enp6s20. The netplan config matches on the ens names,
  # so a different machine type leaves the guest with no network: cloud-init
  # cannot install qemu-guest-agent and the apply times out waiting for it.
  # Set here, not inherited from the template, so the two cannot disagree.
  machine = "pc"

  clone {
    vm_id = var.template_vm_id
    full  = true
  }

  cpu {
    cores   = each.value.vcpu
    sockets = 1
    type    = "host"
  }

  memory {
    dedicated = each.value.memory_mib
  }

  # The single controller gives each disk its own I/O thread.
  scsi_hardware = "virtio-scsi-single"

  disk {
    datastore_id = var.storage
    interface    = "scsi0"
    size         = each.value.disk_gb
    iothread     = true
  }

  # One NIC per entry, in order, so the Nth device gets the Nth ens name.
  dynamic "network_device" {
    for_each = each.value.nics
    content {
      bridge  = network_device.value.bridge
      vlan_id = network_device.value.vlan
      model   = "virtio"
    }
  }

  # Waiting for the agent to report addresses proves cloud-init ran.
  agent {
    enabled = true
  }

  # A serial console is the only way into a guest whose network config is wrong.
  serial_device {}

  vga {
    type = "serial0"
  }

  operating_system {
    type = "l26"
  }

  initialization {
    datastore_id         = var.storage
    user_data_file_id    = proxmox_virtual_environment_file.user_data[each.key].id
    network_data_file_id = proxmox_virtual_environment_file.network_data[each.key].id
  }
}
