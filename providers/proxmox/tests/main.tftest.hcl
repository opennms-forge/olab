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
}

run "plan_monitoring" {
  command = plan

  variables {
    # A monitoring lab with a DHCP outside NIC, kept in sync by tests/test_tofu.py.
    deployment              = jsondecode(file("tests/monitoring.tfvars.json")).deployment
    nodes                   = jsondecode(file("tests/monitoring.tfvars.json")).nodes
    networks                = jsondecode(file("tests/monitoring.tfvars.json")).networks
    ssh_public_key          = jsondecode(file("tests/monitoring.tfvars.json")).ssh_public_key
    admin_user              = jsondecode(file("tests/monitoring.tfvars.json")).admin_user
    proxmox_endpoint        = jsondecode(file("tests/monitoring.tfvars.json")).proxmox_endpoint
    proxmox_insecure        = jsondecode(file("tests/monitoring.tfvars.json")).proxmox_insecure
    proxmox_ssh_username    = jsondecode(file("tests/monitoring.tfvars.json")).proxmox_ssh_username
    proxmox_node            = jsondecode(file("tests/monitoring.tfvars.json")).proxmox_node
    storage                 = jsondecode(file("tests/monitoring.tfvars.json")).storage
    snippets_datastore      = jsondecode(file("tests/monitoring.tfvars.json")).snippets_datastore
    template_vm_id          = jsondecode(file("tests/monitoring.tfvars.json")).template_vm_id
    proxmox_ssh_private_key = "tests/placeholder-private-key"
  }

  assert {
    condition     = length(proxmox_virtual_environment_vm.vm["monitor"].network_device) == 3 + 1
    error_message = "the monitor VM has mgmt, db, msgbus and outside NICs"
  }

  assert {
    condition = (
      proxmox_virtual_environment_vm.vm["monitor"].network_device[3].bridge == "vmbr2"
      && proxmox_virtual_environment_vm.vm["monitor"].network_device[3].vlan_id == 20
    )
    error_message = "the outside NIC sits on the outside bridge and VLAN"
  }

  assert {
    condition = (
      yamldecode(proxmox_virtual_environment_file.network_data["monitor"].source_raw[0].data).ethernets.ens21.dhcp4
      && !can(yamldecode(proxmox_virtual_environment_file.network_data["monitor"].source_raw[0].data).ethernets.ens21.addresses)
    )
    error_message = "the outside NIC takes its address from DHCP"
  }

  assert {
    condition     = !can(yamldecode(proxmox_virtual_environment_file.network_data["monitor"].source_raw[0].data).ethernets.ens18.routes)
    error_message = "the monitor's mgmt NIC has no default route"
  }

  assert {
    condition     = yamldecode(proxmox_virtual_environment_file.network_data["core"].source_raw[0].data).ethernets.ens18.routes[0].to == "default"
    error_message = "other nodes keep the default route on mgmt"
  }
  assert {
    condition     = contains(keys(output.guest_addresses), "monitor")
    error_message = "guest_addresses keys each node's per-interface addresses by node"
  }
}
