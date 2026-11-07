# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

# Plans the first lab against a mocked provider, so it runs without a Proxmox host.
mock_provider "proxmox" {
  # The VM validates snippet ids, so the mock must return a well-formed one.
  mock_resource "proxmox_virtual_environment_file" {
    defaults = {
      id = "local:snippets/mock.yaml"
    }
  }
}

variables {
  proxmox_api_token = "mock-token"
}

run "plan_core_single" {
  command = plan

  variables {
    # Same values the CLI writes to olab.auto.tfvars.json, kept in sync by tests/test_tofu.py.
    deployment           = jsondecode(file("tests/core-single.tfvars.json")).deployment
    nodes                = jsondecode(file("tests/core-single.tfvars.json")).nodes
    networks             = jsondecode(file("tests/core-single.tfvars.json")).networks
    ssh_public_key       = jsondecode(file("tests/core-single.tfvars.json")).ssh_public_key
    admin_user           = jsondecode(file("tests/core-single.tfvars.json")).admin_user
    proxmox_endpoint     = jsondecode(file("tests/core-single.tfvars.json")).proxmox_endpoint
    proxmox_insecure     = jsondecode(file("tests/core-single.tfvars.json")).proxmox_insecure
    proxmox_ssh_username = jsondecode(file("tests/core-single.tfvars.json")).proxmox_ssh_username
    proxmox_node         = jsondecode(file("tests/core-single.tfvars.json")).proxmox_node
    storage              = jsondecode(file("tests/core-single.tfvars.json")).storage
    snippets_datastore   = jsondecode(file("tests/core-single.tfvars.json")).snippets_datastore
    template_vm_id       = jsondecode(file("tests/core-single.tfvars.json")).template_vm_id
    # The fixture key path does not exist here. The provider is mocked, so a placeholder will do.
    proxmox_ssh_private_key = "tests/placeholder-private-key"
  }

  assert {
    condition     = length(proxmox_virtual_environment_vm.vm) == 3
    error_message = "expected three VMs"
  }

  assert {
    condition     = sort([for vm in proxmox_virtual_environment_vm.vm : tostring(vm.vm_id)]) == tolist(["7000", "7001", "7002"])
    error_message = "expected VM ids 7000..7002"
  }

  assert {
    condition     = alltrue([for vm in proxmox_virtual_environment_vm.vm : vm.machine == "q35"])
    error_message = "machine type must be q35, matching the KVM provider"
  }

  assert {
    condition     = strcontains(proxmox_virtual_environment_file.network_data["core"].source_raw[0].data, "10.42.0.0/16")
    error_message = "core's cloud-init network config must carry the route to nl6's simulated network"
  }

  assert {
    condition     = alltrue([for f in proxmox_virtual_environment_file.user_data : strcontains(f.source_raw[0].data, "/etc/apt/apt.conf.d/99olab-no-periodic")])
    error_message = "every node's cloud-init user data must turn off apt's periodic jobs (#79)"
  }

  assert {
    condition     = alltrue([for vm in proxmox_virtual_environment_vm.vm : length(vm.numa) == 0 && (vm.cpu[0].affinity == null || vm.cpu[0].affinity == "")])
    error_message = "without numa in the config no VM is pinned"
  }
}

run "plan_gateway" {
  command = plan

  variables {
    # A gateway lab with an isolated mgmt network and a DHCP outside NIC, kept in sync by tests/test_tofu.py.
    deployment              = jsondecode(file("tests/gateway.tfvars.json")).deployment
    nodes                   = jsondecode(file("tests/gateway.tfvars.json")).nodes
    networks                = jsondecode(file("tests/gateway.tfvars.json")).networks
    ssh_public_key          = jsondecode(file("tests/gateway.tfvars.json")).ssh_public_key
    admin_user              = jsondecode(file("tests/gateway.tfvars.json")).admin_user
    proxmox_endpoint        = jsondecode(file("tests/gateway.tfvars.json")).proxmox_endpoint
    proxmox_insecure        = jsondecode(file("tests/gateway.tfvars.json")).proxmox_insecure
    proxmox_ssh_username    = jsondecode(file("tests/gateway.tfvars.json")).proxmox_ssh_username
    proxmox_node            = jsondecode(file("tests/gateway.tfvars.json")).proxmox_node
    storage                 = jsondecode(file("tests/gateway.tfvars.json")).storage
    snippets_datastore      = jsondecode(file("tests/gateway.tfvars.json")).snippets_datastore
    template_vm_id          = jsondecode(file("tests/gateway.tfvars.json")).template_vm_id
    proxmox_ssh_private_key = "tests/placeholder-private-key"
  }

  assert {
    condition     = length(proxmox_virtual_environment_vm.vm["gw"].network_device) == 2
    error_message = "the gateway VM has mgmt and outside NICs"
  }

  assert {
    condition = alltrue([
      for vm in proxmox_virtual_environment_vm.vm : vm.network_device[0].bridge == "vmbr1" && vm.network_device[0].vlan_id == 3000
    ])
    error_message = "every NIC 0 sits on the isolated mgmt network: the internal bridge and the mgmt VLAN"
  }

  assert {
    condition = (
      proxmox_virtual_environment_vm.vm["gw"].network_device[1].bridge == "vmbr2"
      && proxmox_virtual_environment_vm.vm["gw"].network_device[1].vlan_id == 20
    )
    error_message = "the outside NIC sits on the outside bridge and VLAN"
  }

  assert {
    condition = (
      yamldecode(proxmox_virtual_environment_file.network_data["gw"].source_raw[0].data).ethernets.ens19.dhcp4
      && !can(yamldecode(proxmox_virtual_environment_file.network_data["gw"].source_raw[0].data).ethernets.ens19.addresses)
    )
    error_message = "the outside NIC takes its address from DHCP"
  }

  assert {
    condition     = !can(yamldecode(proxmox_virtual_environment_file.network_data["gw"].source_raw[0].data).ethernets.ens18.routes)
    error_message = "the gateway's mgmt NIC has no default route"
  }

  assert {
    condition     = yamldecode(proxmox_virtual_environment_file.network_data["core"].source_raw[0].data).ethernets.ens18.routes[0].via == "198.18.0.1"
    error_message = "lab VMs route through the gateway's mgmt address"
  }

  assert {
    condition     = contains(keys(output.guest_addresses), "gw")
    error_message = "guest_addresses keys each node's per-interface addresses by node"
  }

  assert {
    condition = (
      { for f in yamldecode(proxmox_virtual_environment_file.user_data["gw"].source_raw[0].data).write_files : f.path => f.content if f.path != "/etc/apt/apt.conf.d/99olab-no-periodic" }
      == { for f in var.nodes["gw"].gateway_boot.files : f.path => f.content }
    )
    error_message = "the gateway writes exactly the files olab rendered in gateway_boot"
  }

  assert {
    condition     = contains(yamldecode(proxmox_virtual_environment_file.user_data["gw"].source_raw[0].data).packages, "nftables")
    error_message = "the gateway installs nftables"
  }

  assert {
    condition = (
      [for c in yamldecode(proxmox_virtual_environment_file.user_data["gw"].source_raw[0].data).runcmd : join(" ", c)]
      == [
        "sysctl --system",
        "systemctl daemon-reload",
        "systemctl enable --now olab-gateway.service",
        "systemctl restart systemd-resolved",
        "systemctl enable --now qemu-guest-agent",
      ]
    )
    error_message = "the gateway applies forwarding, NAT and DNS before the guest agent reports it up"
  }

  assert {
    condition = (
      yamldecode(proxmox_virtual_environment_file.user_data["core"].source_raw[0].data).packages == ["qemu-guest-agent"]
      && length(yamldecode(proxmox_virtual_environment_file.user_data["core"].source_raw[0].data).runcmd) == 1
      && length(yamldecode(proxmox_virtual_environment_file.user_data["core"].source_raw[0].data).write_files) == 1
    )
    error_message = "a node without gateway_boot keeps its plain user data"
  }
}

run "plan_numa" {
  command = plan

  variables {
    # A lab with NUMA placement, kept in sync by tests/test_tofu.py.
    deployment              = jsondecode(file("tests/numa.tfvars.json")).deployment
    nodes                   = jsondecode(file("tests/numa.tfvars.json")).nodes
    networks                = jsondecode(file("tests/numa.tfvars.json")).networks
    ssh_public_key          = jsondecode(file("tests/numa.tfvars.json")).ssh_public_key
    admin_user              = jsondecode(file("tests/numa.tfvars.json")).admin_user
    proxmox_endpoint        = jsondecode(file("tests/numa.tfvars.json")).proxmox_endpoint
    proxmox_insecure        = jsondecode(file("tests/numa.tfvars.json")).proxmox_insecure
    proxmox_ssh_username    = jsondecode(file("tests/numa.tfvars.json")).proxmox_ssh_username
    proxmox_node            = jsondecode(file("tests/numa.tfvars.json")).proxmox_node
    storage                 = jsondecode(file("tests/numa.tfvars.json")).storage
    snippets_datastore      = jsondecode(file("tests/numa.tfvars.json")).snippets_datastore
    template_vm_id          = jsondecode(file("tests/numa.tfvars.json")).template_vm_id
    proxmox_api_token       = null
    proxmox_password        = "mock-password" # gitleaks:allow
    proxmox_ssh_private_key = "tests/placeholder-private-key"
  }

  assert {
    condition     = proxmox_virtual_environment_vm.vm["core"].cpu[0].affinity == "4-7" && proxmox_virtual_environment_vm.vm["core"].cpu[0].numa == true
    error_message = "core's vCPUs are pinned to host node 1's CPUs"
  }

  assert {
    condition = (
      proxmox_virtual_environment_vm.vm["core"].numa[0].device == "numa0"
      && proxmox_virtual_environment_vm.vm["core"].numa[0].cpus == "0-3"
      && proxmox_virtual_environment_vm.vm["core"].numa[0].memory == 16384
      && proxmox_virtual_environment_vm.vm["core"].numa[0].hostnodes == "1"
      && proxmox_virtual_environment_vm.vm["core"].numa[0].policy == "bind"
    )
    error_message = "core's guest NUMA node binds all its memory to host node 1"
  }

  assert {
    condition     = proxmox_virtual_environment_vm.vm["database"].cpu[0].affinity == "0-3" && proxmox_virtual_environment_vm.vm["database"].numa[0].hostnodes == "0"
    error_message = "database sits on host node 0"
  }
}
