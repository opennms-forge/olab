# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

provider "proxmox" {
  endpoint  = var.proxmox_endpoint
  api_token = var.proxmox_api_token
  # CPU affinity is root-only and Proxmox VE refuses it from any API token, so a lab with
  # NUMA placement logs in as root@pam with a password instead.
  username = var.proxmox_password == null ? null : "root@pam"
  password = var.proxmox_password
  insecure = var.proxmox_insecure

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
      # The provider waits for the guest agent to report addresses. On a gateway the
      # agent starts last, so a reporting agent means NAT, forward and DNS are up.
      package_update = true
      packages       = concat(["qemu-guest-agent"], n.gateway_boot == null ? [] : n.gateway_boot.packages)
      runcmd         = concat(n.gateway_boot == null ? [] : n.gateway_boot.runcmd, [["systemctl", "enable", "--now", "qemu-guest-agent"]])
      # Turn off apt's periodic jobs before they can start. Unattended-upgrades restarted
      # sshd and networkd mid-playbook and dropped Ansible's connection (#79).
      # write_files runs before network-online.target, which apt-daily*.service wait for.
      write_files = concat([{
        path    = "/etc/apt/apt.conf.d/99olab-no-periodic"
        content = "APT::Periodic::Update-Package-Lists \"0\";\nAPT::Periodic::Unattended-Upgrade \"0\";\n"
      }], n.gateway_boot == null ? [] : n.gateway_boot.files)
    })])
  }

  # Netplan v2, matched by NIC name.
  # The default route and DNS go on the NIC with a gateway. That is mgmt, except on a
  # gateway node, where it is the outside NIC.
  # Each extra route goes on the NIC whose network holds its next hop.
  nic_routes = {
    for key, n in var.nodes : key => {
      for nic in n.nics : nic.name => concat(
        nic.gateway == null ? [] : [{ to = "default", via = nic.gateway }],
        nic.dhcp ? [] : [for r in n.routes : r if cidrcontains("${nic.address}/${nic.prefix}", r.via)],
      )
    }
  }

  network_data = {
    for key, n in var.nodes : key => yamlencode({
      version = 2
      ethernets = {
        for nic in n.nics : nic.name => merge(
          { match = { name = nic.name }, dhcp4 = nic.dhcp },
          # A DHCP NIC (a gateway node's outside NIC) takes its address from the network.
          nic.dhcp ? {} : { addresses = ["${nic.address}/${nic.prefix}"] },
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

  # q35, like the KVM provider. Proxmox gives each virtio NIC a hotplug slot,
  # so the guest names NIC n ens{18+n} (slot name) with enp6s{18+n} only as
  # an altname. The netplan config and nl6_net_interface use the ens names,
  # which Ansible facts list; they hold on pc (i440fx) as well.
  # Set here, not inherited from the template, so the two cannot disagree.
  machine = "q35"

  clone {
    vm_id = var.template_vm_id
    full  = true
  }

  cpu {
    cores   = each.value.vcpu
    sockets = 1
    type    = "host"
    # CPU affinity needs the root@pam password login, see the provider block.
    affinity = each.value.numa == null ? null : each.value.numa.cpus
    numa     = each.value.numa == null ? null : true
  }

  # One guest node with all vCPUs and memory, bound to the host node. Bind keeps the memory on the
  # node under pressure and away from numa_balancing.
  dynamic "numa" {
    for_each = each.value.numa == null ? [] : [each.value.numa]
    content {
      device    = "numa0"
      cpus      = "0-${each.value.vcpu - 1}"
      memory    = each.value.memory_mib
      hostnodes = tostring(numa.value.host_node)
      policy    = "bind"
    }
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
