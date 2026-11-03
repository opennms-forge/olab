# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0

# Plans the first lab against a mocked provider, so it runs without a KVM host.
mock_provider "libvirt" {}

run "plan_core_single" {
  command = plan

  variables {
    # Same values the CLI writes to olab.auto.tfvars.json, kept in sync by tests/test_tofu.py.
    deployment     = jsondecode(file("tests/core-single.tfvars.json")).deployment
    nodes          = jsondecode(file("tests/core-single.tfvars.json")).nodes
    networks       = jsondecode(file("tests/core-single.tfvars.json")).networks
    ssh_public_key = jsondecode(file("tests/core-single.tfvars.json")).ssh_public_key
    admin_user     = jsondecode(file("tests/core-single.tfvars.json")).admin_user
    libvirt_uri    = jsondecode(file("tests/core-single.tfvars.json")).libvirt_uri
    storage_pool   = jsondecode(file("tests/core-single.tfvars.json")).storage_pool
    base_volume    = jsondecode(file("tests/core-single.tfvars.json")).base_volume
  }

  assert {
    condition     = sort([for n in libvirt_network.internal : n.name]) == tolist(["olab-core-single-db", "olab-core-single-sim"])
    error_message = "expected the isolated networks olab-core-single-db and olab-core-single-sim"
  }

  assert {
    condition     = alltrue([for n in libvirt_network.internal : n.forward == null])
    error_message = "internal networks must be isolated (no forward mode)"
  }

  assert {
    condition     = length(libvirt_domain.vm) == 3
    error_message = "expected three domains"
  }

  assert {
    condition     = libvirt_domain.vm["core"].devices.interfaces[1].source.network.network == "olab-core-single-db"
    error_message = "core's second interface must sit on olab-core-single-db"
  }

  assert {
    condition     = libvirt_domain.vm["core"].devices.interfaces[0].source.bridge.bridge == "br0"
    error_message = "with mgmt.bridge the mgmt interface attaches to the host bridge"
  }

  assert {
    condition     = !strcontains(libvirt_cloudinit_disk.ci["core"].network_config, "set-name")
    error_message = "netplan must not rename NICs, renaming at boot is racy"
  }

  assert {
    condition = (
      yamldecode(libvirt_cloudinit_disk.ci["core"].network_config).ethernets.enp2s0.match.macaddress
      == libvirt_domain.vm["core"].devices.interfaces[1].mac.address
    )
    error_message = "netplan must match NIC 1 by the MAC the domain gives it"
  }

  assert {
    condition     = strcontains(libvirt_cloudinit_disk.ci["core"].network_config, "10.42.0.0/16")
    error_message = "core's cloud-init network config must carry the route to nl6's simulated network"
  }

  assert {
    condition     = alltrue([for d in libvirt_cloudinit_disk.ci : strcontains(d.user_data, "/etc/apt/apt.conf.d/99olab-no-periodic")])
    error_message = "every node's cloud-init user data must turn off apt's periodic jobs (#79)"
  }
}

run "plan_mgmt_libvirt_network" {
  command = plan

  variables {
    deployment     = jsondecode(file("tests/core-single.tfvars.json")).deployment
    networks       = jsondecode(file("tests/core-single.tfvars.json")).networks
    ssh_public_key = jsondecode(file("tests/core-single.tfvars.json")).ssh_public_key
    admin_user     = jsondecode(file("tests/core-single.tfvars.json")).admin_user
    libvirt_uri    = jsondecode(file("tests/core-single.tfvars.json")).libvirt_uri
    storage_pool   = jsondecode(file("tests/core-single.tfvars.json")).storage_pool
    base_volume    = jsondecode(file("tests/core-single.tfvars.json")).base_volume
    # The fixture uses mgmt.bridge. Swap NIC 0 of every node to mgmt.network.
    nodes = {
      for k, n in jsondecode(file("tests/core-single.tfvars.json")).nodes : k => merge(n, {
        nics = concat([merge(n.nics[0], { bridge = null, libvirt_network = "olab-mgmt" })], slice(n.nics, 1, length(n.nics)))
      })
    }
  }

  assert {
    condition     = libvirt_domain.vm["core"].devices.interfaces[0].source.network.network == "olab-mgmt"
    error_message = "with mgmt.network the mgmt interface attaches to that libvirt network"
  }

  assert {
    condition     = libvirt_domain.vm["core"].devices.interfaces[0].source.bridge == null
    error_message = "with mgmt.network the mgmt interface has no bridge source"
  }
}

run "plan_monitoring" {
  command = plan

  variables {
    # A monitoring lab with a DHCP outside NIC, kept in sync by tests/test_tofu.py.
    deployment     = jsondecode(file("tests/monitoring.tfvars.json")).deployment
    nodes          = jsondecode(file("tests/monitoring.tfvars.json")).nodes
    networks       = jsondecode(file("tests/monitoring.tfvars.json")).networks
    ssh_public_key = jsondecode(file("tests/monitoring.tfvars.json")).ssh_public_key
    admin_user     = jsondecode(file("tests/monitoring.tfvars.json")).admin_user
    libvirt_uri    = jsondecode(file("tests/monitoring.tfvars.json")).libvirt_uri
    storage_pool   = jsondecode(file("tests/monitoring.tfvars.json")).storage_pool
    base_volume    = jsondecode(file("tests/monitoring.tfvars.json")).base_volume
  }

  assert {
    condition     = length(libvirt_domain.vm["monitor"].devices.interfaces) == 3 + 1
    error_message = "the monitor domain has mgmt, db, msgbus and outside interfaces"
  }

  assert {
    condition     = libvirt_domain.vm["monitor"].devices.interfaces[3].source.bridge.bridge == "br1"
    error_message = "the outside interface attaches to the outside bridge"
  }

  assert {
    condition = (
      yamldecode(libvirt_cloudinit_disk.ci["monitor"].network_config).ethernets.enp4s0.dhcp4
      && !can(yamldecode(libvirt_cloudinit_disk.ci["monitor"].network_config).ethernets.enp4s0.addresses)
    )
    error_message = "the outside NIC takes its address from DHCP"
  }

  assert {
    condition     = !can(yamldecode(libvirt_cloudinit_disk.ci["monitor"].network_config).ethernets.enp1s0.routes)
    error_message = "the monitor's mgmt NIC has no default route"
  }

  assert {
    condition     = yamldecode(libvirt_cloudinit_disk.ci["core"].network_config).ethernets.enp1s0.routes[0].to == "default"
    error_message = "other nodes keep the default route on mgmt"
  }
}
