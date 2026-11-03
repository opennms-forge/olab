# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

output "addresses" {
  value       = { for key, n in var.nodes : key => n.nics[0].address }
  description = "Management address per node"
}

output "default_address" {
  value       = { for key, vm in vsphere_virtual_machine.vm : key => vm.default_ip_address }
  description = "Address of the NIC with the default route per node, which is a monitoring node's DHCP outside NIC"
}
