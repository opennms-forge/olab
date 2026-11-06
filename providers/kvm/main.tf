# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

provider "libvirt" {
  # olab runs tofu in a container without an ssh-agent. The URI names the mounted
  # private key and the host-key policy, see olab.tofu._libvirt_uri.
  uri = var.libvirt_uri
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
      # On a gateway the agent starts last, after NAT, forward and DNS are up.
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

  # Netplan v2, matched by MAC. No rename: q35 + libvirt place NIC n on pcie
  # root port n+1, so the guest names it enp{n+1}s0 (enp1s0, enp2s0, ...).
  # Renaming at boot races with the interface coming up and can fail with
  # "busy", which leaves the VM on DHCP. The deterministic MACs make the match exact.
  network_config = {
    for key, n in var.nodes : key => yamlencode({
      version = 2
      ethernets = {
        for nic in n.nics : nic.name => merge(
          { match = { macaddress = nic.mac }, dhcp4 = nic.dhcp },
          # A DHCP NIC (a gateway node's outside NIC) takes its address from the network.
          nic.dhcp ? {} : { addresses = ["${nic.address}/${nic.prefix}"] },
          nic.gateway == null ? {} : { nameservers = { addresses = n.dns } },
          length(local.nic_routes[key][nic.name]) == 0 ? {} : { routes = local.nic_routes[key][nic.name] },
        )
      }
    })
  }
}

# Isolated: no forward mode and no IP, so libvirt runs no DHCP and the host has
# no address on it. Only the guests talk to each other.
resource "libvirt_network" "internal" {
  for_each = var.networks

  name      = "olab-${var.deployment}-${each.key}"
  autostart = true

  # Left unset, libvirt picks the next virbrN for each network, and networks created
  # in parallel can collide on one name (#185). Bridge names have at most 15
  # characters; 11 leave room for the "<bridge>-nic" device older libvirt adds.
  bridge = {
    name = "olab${substr(sha1("${var.deployment}/${each.key}"), 0, 7)}"
  }

  # A lab created before #185 runs on virbrN. Replacing its networks would leave the
  # running domains detached from the new bridges, so it keeps them until `olab down`.
  lifecycle {
    ignore_changes = [bridge]
  }
}

# OS disk per node, a qcow2 overlay on the base image `olab prepare` placed.
# A relative backing path resolves against the new volume's directory, which is
# the same pool, so no host path is needed here.
resource "libvirt_volume" "os" {
  for_each = var.nodes

  name = "${each.value.hostname}.qcow2"
  pool = var.storage_pool

  target = {
    format = { type = "qcow2" }
  }

  backing_store = {
    path   = var.base_volume
    format = { type = "qcow2" }
  }

  capacity      = each.value.disk_gb
  capacity_unit = "GiB"
}

# Built where tofu runs, then uploaded into the pool as an ISO volume.
resource "libvirt_cloudinit_disk" "ci" {
  for_each = var.nodes

  name           = "${each.value.hostname}-cloudinit"
  user_data      = local.user_data[each.key]
  meta_data      = "instance-id: ${each.value.hostname}\nlocal-hostname: ${each.value.hostname}\n"
  network_config = local.network_config[each.key]
}

resource "libvirt_volume" "ci_iso" {
  for_each = var.nodes

  name = "${each.value.hostname}-cloudinit.iso"
  pool = var.storage_pool

  create = {
    content = {
      url = "file://${libvirt_cloudinit_disk.ci[each.key].path}"
    }
  }
}

resource "libvirt_domain" "vm" {
  for_each = var.nodes

  name        = each.value.hostname
  type        = "kvm"
  running     = true
  memory      = each.value.memory_mib
  memory_unit = "MiB"
  vcpu        = each.value.vcpu

  # The libvirt default is qemu64, a baseline CPU without SSE4.2 or AVX.
  cpu = {
    mode = "host-passthrough"
  }

  os = {
    type         = "hvm"
    type_arch    = "x86_64"
    type_machine = "q35"
    boot         = [{ dev = "hd" }]
  }

  features = {
    acpi = true
  }

  devices = {
    disks = [
      {
        source = {
          volume = {
            pool   = libvirt_volume.os[each.key].pool
            volume = libvirt_volume.os[each.key].name
          }
        }
        driver = {
          name = "qemu"
          type = "qcow2"
        }
        target = {
          dev = "vda"
          bus = "virtio"
        }
      },
      {
        device = "cdrom"
        source = {
          volume = {
            pool   = libvirt_volume.ci_iso[each.key].pool
            volume = libvirt_volume.ci_iso[each.key].name
          }
        }
        target = {
          dev = "sdb"
          bus = "sata"
        }
      },
    ]

    # One interface per NIC, in order. The MAC ties each to its netplan entry.
    # mgmt attaches to a host bridge (mgmt.bridge) or an existing libvirt network
    # (mgmt.network). Internal NICs attach to the networks created above.
    interfaces = [
      for nic in each.value.nics : {
        mac   = { address = nic.mac }
        model = { type = "virtio" }
        source = {
          bridge = nic.bridge == null ? null : { bridge = nic.bridge }
          network = nic.bridge != null ? null : {
            network = contains(keys(var.networks), nic.network) ? libvirt_network.internal[nic.network].name : nic.libvirt_network
          }
        }
      }
    ]

    # A serial console is the only way into a guest whose network config is wrong.
    consoles = [
      {
        type        = "pty"
        target_port = 0
        target_type = "serial"
      }
    ]

    channels = [
      {
        target = {
          virt_io = {
            name = "org.qemu.guest_agent.0"
          }
        }
        source = {
          unix = {}
        }
      }
    ]
  }
}
