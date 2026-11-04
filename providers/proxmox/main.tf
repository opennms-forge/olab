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
  # A gateway routes the isolated mgmt network to outside from first boot. cloud-init
  # writes files before it installs packages and runs commands, so runcmd can apply them.
  # The unit reloads olab's nft table on every boot. It loads only that table, which the
  # nft text deletes and recreates, and never flushes the ruleset.
  gateway_unit = <<-EOT
    [Unit]
    Description=olab gateway NAT and forward rules
    After=nftables.service

    [Service]
    Type=oneshot
    RemainAfterExit=yes
    ExecStart=/usr/sbin/nft -f /etc/olab/gateway.nft

    [Install]
    WantedBy=multi-user.target
  EOT

  gateway_files = {
    for key, n in var.nodes : key => n.gateway_boot == null ? [] : [
      { path = "/etc/olab/gateway.nft", content = n.gateway_boot.nft },
      { path = "/etc/systemd/resolved.conf.d/olab-gateway.conf", content = n.gateway_boot.resolved },
      { path = "/etc/sysctl.d/90-olab-forward.conf", content = n.gateway_boot.sysctl },
      { path = "/etc/systemd/system/olab-gateway.service", content = local.gateway_unit },
    ]
  }

  gateway_runcmd = [
    ["sysctl", "--system"],
    ["systemctl", "daemon-reload"],
    ["systemctl", "enable", "--now", "olab-gateway.service"],
    ["systemctl", "restart", "systemd-resolved"],
  ]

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
      packages       = concat(["qemu-guest-agent"], n.gateway_boot == null ? [] : ["nftables"])
      runcmd         = concat(n.gateway_boot == null ? [] : local.gateway_runcmd, [["systemctl", "enable", "--now", "qemu-guest-agent"]])
      # Turn off apt's periodic jobs before they can start. Unattended-upgrades restarted
      # sshd and networkd mid-playbook and dropped Ansible's connection (#79).
      # write_files runs before network-online.target, which apt-daily*.service wait for.
      write_files = concat([{
        path    = "/etc/apt/apt.conf.d/99olab-no-periodic"
        content = "APT::Periodic::Update-Package-Lists \"0\";\nAPT::Periodic::Unattended-Upgrade \"0\";\n"
      }], local.gateway_files[key])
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
