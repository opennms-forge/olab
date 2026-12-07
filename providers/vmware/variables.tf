# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

variable "deployment" {
  type        = string
  description = "Deployment name, the prefix of the internal port groups"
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
      portgroup       = string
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
  }))
  description = "One entry per VM. NIC 0 is mgmt, then the component's networks in spec order, then a gateway's outside NIC."
}

variable "networks" {
  type        = map(object({ cidr = string }))
  description = "Internal networks of the deployment. One distributed port group each."
}

variable "ssh_public_key" {
  type        = string
  description = "Public key authorized for admin_user"
}

variable "admin_user" {
  type        = string
  description = "Login user cloud-init creates, with passwordless sudo"
}

variable "vsphere_server" {
  type        = string
  description = "vCenter server name"
}

variable "vsphere_user" {
  type        = string
  description = "vCenter user"
}

variable "vsphere_password" {
  type        = string
  sensitive   = true
  description = "vCenter password, passed by the CLI as TF_VAR_vsphere_password"
}

variable "vsphere_insecure" {
  type        = bool
  default     = false
  description = "Accept a vCenter certificate that does not verify"
}

variable "datacenter" {
  type        = string
  description = "Datacenter that holds the cluster, datastore, switch and template"
}

variable "cluster" {
  type        = string
  description = "Compute cluster whose resource pool runs the VMs"
}

variable "datastore" {
  type        = string
  description = "Datastore for the VM disks"
}

variable "folder" {
  type        = string
  description = "VM folder, created by `olab prepare`"
}

variable "host" {
  type        = string
  default     = null
  description = "ESXi host to place every VM on; null lets DRS place them"
}

variable "measurement" {
  type        = bool
  default     = false
  description = "Hold the lab still: DRS may not move its VMs and their memory is fully reserved"
}

variable "template" {
  type        = string
  description = "Name of the template `olab prepare` created"
}

variable "switch" {
  type        = string
  description = "Distributed switch the internal port groups are created on"
}

variable "outside_portgroup" {
  type        = string
  default     = null
  description = "Pre-existing port group for a gateway's outside NIC; null without one"
}
