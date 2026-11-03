# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

output "addresses" {
  value       = { for key, n in var.nodes : key => n.nics[0].address }
  description = "Management address per node"
}

output "guest_addresses" {
  value       = { for key, vm in proxmox_virtual_environment_vm.vm : key => zipmap(vm.network_interface_names, vm.ipv4_addresses) }
  description = "IPv4 addresses the guest agent reports per node and interface name, for a monitoring node's DHCP outside address"
}
