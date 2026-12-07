# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
#
# vSphere root. One distributed port group per internal network, one VM per node cloned
# from the template `olab prepare` built. cloud-init reaches the guest through guestinfo
# properties, which the VMware datasource reads via open-vm-tools; the template carries no
# vApp configuration, so the OVF datasource does not claim the clone.

provider "vsphere" {
  vsphere_server       = var.vsphere_server
  user                 = var.vsphere_user
  password             = var.vsphere_password
  allow_unverified_ssl = var.vsphere_insecure
}

data "vsphere_datacenter" "dc" {
  name = var.datacenter
}

data "vsphere_compute_cluster" "cluster" {
  name          = var.cluster
  datacenter_id = data.vsphere_datacenter.dc.id
}

data "vsphere_datastore" "ds" {
  name          = var.datastore
  datacenter_id = data.vsphere_datacenter.dc.id
}

data "vsphere_distributed_virtual_switch" "dvs" {
  name          = var.switch
  datacenter_id = data.vsphere_datacenter.dc.id
}

# A gateway lab creates its mgmt port group with the internal ones, so there is nothing to look up.
data "vsphere_network" "mgmt" {
  count         = contains(keys(var.networks), "mgmt") ? 0 : 1
  name          = local.mgmt_portgroup
  datacenter_id = data.vsphere_datacenter.dc.id
}

# The pre-existing port group a gateway node's outside NIC sits on.
data "vsphere_network" "outside" {
  count         = var.outside_portgroup == null ? 0 : 1
  name          = var.outside_portgroup
  datacenter_id = data.vsphere_datacenter.dc.id
}

data "vsphere_virtual_machine" "template" {
  name          = var.template
  datacenter_id = data.vsphere_datacenter.dc.id
}

data "vsphere_host" "host" {
  count         = var.host == null ? 0 : 1
  name          = var.host
  datacenter_id = data.vsphere_datacenter.dc.id
}

locals {
  # Every node's NIC 0 sits on the same management port group. It is looked up only
  # when it pre-exists, i.e. without mgmt in var.networks.
  mgmt_portgroup = one(distinct([for n in var.nodes : n.nics[0].portgroup]))

  # The allocation puts the same VLAN on every NIC of one network.
  network_vlans = {
    for name in keys(var.networks) : name => one(distinct(flatten([
      for n in var.nodes : [for nic in n.nics : nic.vlan if nic.network == name]
    ])))
  }

  # Network id per NIC network: mgmt, outside and the internal port groups.
  # In a gateway lab mgmt is one of the internal port groups.
  network_ids = merge(
    length(data.vsphere_network.mgmt) == 0 ? {} : { mgmt = data.vsphere_network.mgmt[0].id },
    var.outside_portgroup == null ? {} : { outside = data.vsphere_network.outside[0].id },
    { for name, g in vsphere_distributed_port_group.internal : name => g.id },
  )

  user_data = {
    for key, n in var.nodes : key => join("\n", ["#cloud-config", yamlencode(merge({
      hostname         = n.hostname
      manage_etc_hosts = true
      users = [{
        name                = var.admin_user
        shell               = "/bin/bash"
        sudo                = "ALL=(ALL) NOPASSWD:ALL"
        lock_passwd         = true
        ssh_authorized_keys = [var.ssh_public_key]
      }]
      package_update = true
      packages       = concat(["open-vm-tools"], n.gateway_boot == null ? [] : n.gateway_boot.packages)
      write_files = concat([{
        path    = "/etc/apt/apt.conf.d/99olab-no-periodic"
        content = "APT::Periodic::Update-Package-Lists \"0\";\nAPT::Periodic::Unattended-Upgrade \"0\";\n"
      }], n.gateway_boot == null ? [] : n.gateway_boot.files)
    }, n.gateway_boot == null ? {} : { runcmd = n.gateway_boot.runcmd }))])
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

  # Netplan matches each NIC by the MAC the VM was created with and renames it to the name
  # olab computed (ens160, ens192, ...). A template's own controllers can take those PCI
  # slots, so the kernel names alone would be off by one; the gateway's NAT and firewall
  # and nl6 depend on the computed names.
  network_config = {
    for key, n in var.nodes : key => yamlencode({
      version = 2
      ethernets = {
        for nic in n.nics : nic.name => merge(
          { match = { macaddress = nic.mac }, set-name = nic.name, dhcp4 = nic.dhcp },
          # A DHCP NIC (a gateway node's outside NIC) takes its address from the network.
          nic.dhcp ? {} : { addresses = ["${nic.address}/${nic.prefix}"] },
          nic.gateway == null ? {} : { nameservers = { addresses = n.dns } },
          length(local.nic_routes[key][nic.name]) == 0 ? {} : { routes = local.nic_routes[key][nic.name] },
        )
      }
    })
  }

  # The VMware datasource takes the netplan document from the metadata `network` key.
  metadata = {
    for key, n in var.nodes : key => yamlencode({
      "instance-id"      = n.hostname
      "local-hostname"   = n.hostname
      "network"          = base64encode(local.network_config[key])
      "network.encoding" = "base64"
    })
  }
}

resource "vsphere_distributed_port_group" "internal" {
  for_each = var.networks

  name                            = "olab-${var.deployment}-${each.key}"
  distributed_virtual_switch_uuid = data.vsphere_distributed_virtual_switch.dvs.id
  vlan_id                         = local.network_vlans[each.key]
}

resource "vsphere_virtual_machine" "vm" {
  for_each = var.nodes

  name             = each.value.hostname
  folder           = var.folder
  resource_pool_id = data.vsphere_compute_cluster.cluster.resource_pool_id
  datastore_id     = data.vsphere_datastore.ds.id
  host_system_id   = var.host == null ? null : data.vsphere_host.host[0].id

  num_cpus = each.value.vcpu
  memory   = each.value.memory_mib

  # A measurement lab reserves all of its memory, so the host can never balloon or
  # swap it while the lab is being measured. Both lines are needed: the provider sends
  # the lock flag only when the reservation already equals `memory`, so on its own it
  # is inert. CPU is not reserved: vSphere denominates a CPU reservation in MHz, and a
  # value guessed from the host clock either fails admission control or reserves too
  # little, neither of which shows in the numbers.
  memory_reservation               = var.measurement ? each.value.memory_mib : null
  memory_reservation_locked_to_max = var.measurement

  guest_id  = data.vsphere_virtual_machine.template.guest_id
  firmware  = data.vsphere_virtual_machine.template.firmware
  scsi_type = data.vsphere_virtual_machine.template.scsi_type

  # Readiness is Ansible's job, as on the other providers. A DHCP outside NIC is the
  # exception: olab reads its address from default_address, so tofu waits for it.
  wait_for_guest_net_timeout = each.value.outside_dhcp ? 5 : 0
  wait_for_guest_ip_timeout  = 0

  dynamic "network_interface" {
    for_each = each.value.nics
    content {
      network_id     = local.network_ids[network_interface.value.network]
      adapter_type   = "vmxnet3"
      use_static_mac = true
      mac_address    = network_interface.value.mac
    }
  }

  disk {
    label            = "disk0"
    size             = each.value.disk_gb
    thin_provisioned = true
  }

  clone {
    template_uuid = data.vsphere_virtual_machine.template.id
  }

  extra_config = {
    "guestinfo.userdata"          = base64encode(local.user_data[each.key])
    "guestinfo.userdata.encoding" = "base64"
    "guestinfo.metadata"          = base64encode(local.metadata[each.key])
    "guestinfo.metadata.encoding" = "base64"
  }
}

# DRS may recommend a migration for a measurement lab's VMs but may not perform one.
# "manual" rather than drs_enabled = false, so a run that DRS wanted to move still
# shows up as a recommendation in vCenter instead of being silently suppressed.
resource "vsphere_drs_vm_override" "vm" {
  for_each = var.measurement ? var.nodes : {}

  compute_cluster_id   = data.vsphere_compute_cluster.cluster.id
  virtual_machine_id   = vsphere_virtual_machine.vm[each.key].id
  drs_automation_level = "manual"
}
