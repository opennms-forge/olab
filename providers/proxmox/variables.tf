# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

# Everything except the token arrives in olab.auto.tfvars.json, rendered by olab.tofu.render_vars.

variable "deployment" {
  type        = string
  description = "Deployment name, used as a VM tag"
}

variable "nodes" {
  type = map(object({
    hostname   = string
    memory_mib = number
    vcpu       = number
    disk_gb    = number
    vm_id      = number
    nics = list(object({
      name            = string
      network         = string
      address         = optional(string)
      prefix          = optional(number)
      dhcp            = optional(bool, false)
      gateway         = optional(string)
      bridge          = string
      vlan            = optional(number)
      libvirt_network = optional(string)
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

# Part of the render contract shared by every provider root. The KVM root
# creates one libvirt network per entry; Proxmox only needs the VLAN per NIC.
variable "networks" {
  type        = map(object({ cidr = string }))
  description = "Internal networks of the deployment"
}

variable "ssh_public_key" {
  type        = string
  description = "Public key authorized for admin_user"
}

variable "admin_user" {
  type        = string
  description = "Login user cloud-init creates, with passwordless sudo"
}

variable "proxmox_endpoint" {
  type        = string
  description = "Proxmox VE API URL"
}

variable "proxmox_api_token" {
  type        = string
  sensitive   = true
  default     = null
  description = "Proxmox VE API token. Passed as TF_VAR_proxmox_api_token, never written to a file. Unset when proxmox_password is used."
}

variable "proxmox_password" {
  type        = string
  sensitive   = true
  default     = null
  description = "Password of root@pam, needed for CPU affinity. Passed as TF_VAR_proxmox_password, never written to a file."
}

variable "proxmox_insecure" {
  type        = bool
  description = "Skip TLS verification of the Proxmox VE API"
}

variable "proxmox_ssh_username" {
  type        = string
  description = "SSH user on the Proxmox node, used to upload cloud-init snippets"
}

variable "proxmox_ssh_private_key" {
  type        = string
  description = "Absolute path of the private key for proxmox_ssh_username. olab mounts it at the same path in its container."
}

variable "proxmox_node" {
  type        = string
  description = "Proxmox node that hosts the VMs"
}

variable "storage" {
  type        = string
  description = "Datastore for VM disks"
}

variable "snippets_datastore" {
  type        = string
  description = "File-based datastore with the snippets content type enabled, for cloud-init"
}

variable "template_vm_id" {
  type        = number
  description = "VM id of the template `olab prepare` built, cloned for every node"
}
