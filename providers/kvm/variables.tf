# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

# Everything arrives in olab.auto.tfvars.json, rendered by olab.tofu.render_vars.

variable "deployment" {
  type        = string
  description = "Deployment name, the prefix of the internal libvirt networks"
}

variable "nodes" {
  type = map(object({
    hostname   = string
    memory_mib = number
    vcpu       = number
    disk_gb    = number
    vm_id      = optional(number)
    nics = list(object({
      name            = string
      network         = string
      address         = optional(string)
      prefix          = optional(number)
      dhcp            = optional(bool, false)
      gateway         = optional(string)
      bridge          = optional(string)
      vlan            = optional(number)
      libvirt_network = optional(string)
      mac             = string
    }))
    routes       = list(object({ to = string, via = string }))
    dns          = list(string)
    outside_dhcp = optional(bool, false)
    # Only on a gateway: cloud-init packages, files and commands, rendered by olab, that make it
    # route mgmt to outside from first boot.
    gateway_boot = optional(object({
      packages = list(string)
      files    = list(object({ path = string, content = string }))
      runcmd   = list(list(string))
    }))
    # Set by the placement step: the host NUMA node and the CPU list of that node.
    numa = optional(object({ host_node = number, cpus = string }))
  }))
  description = "One entry per VM. NIC 0 is mgmt, then the component's networks in spec order, then a gateway's outside NIC."
}

variable "networks" {
  type        = map(object({ cidr = string }))
  description = "Internal networks of the deployment. One isolated libvirt network each."
}

variable "ssh_public_key" {
  type        = string
  description = "Public key authorized for admin_user"
}

variable "admin_user" {
  type        = string
  description = "Login user cloud-init creates, with passwordless sudo"
}

variable "libvirt_uri" {
  type        = string
  description = "libvirt connection URI, with the key file and host-key policy in its query"
}

variable "storage_pool" {
  type        = string
  description = "Directory-backed libvirt storage pool for VM disks and cloud-init ISOs"
}

variable "base_volume" {
  type        = string
  description = "Absolute path of the base image volume `olab prepare` placed in storage_pool"
}
