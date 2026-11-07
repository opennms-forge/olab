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
    condition     = libvirt_network.internal["db"].bridge.name == "olabbb9c441" && libvirt_network.internal["db"].bridge.name != libvirt_network.internal["sim"].bridge.name
    error_message = "db and sim get their own olab bridge names (#185)"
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

  assert {
    condition     = alltrue([for d in libvirt_domain.vm : d.vcpu_cpuset == null && d.numa_tune == null])
    error_message = "without numa in the config no domain is pinned"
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

run "plan_gateway" {
  command = plan

  variables {
    # A gateway lab with an isolated mgmt network and a DHCP outside NIC, kept in sync by tests/test_tofu.py.
    deployment     = jsondecode(file("tests/gateway.tfvars.json")).deployment
    nodes          = jsondecode(file("tests/gateway.tfvars.json")).nodes
    networks       = jsondecode(file("tests/gateway.tfvars.json")).networks
    ssh_public_key = jsondecode(file("tests/gateway.tfvars.json")).ssh_public_key
    admin_user     = jsondecode(file("tests/gateway.tfvars.json")).admin_user
    libvirt_uri    = jsondecode(file("tests/gateway.tfvars.json")).libvirt_uri
    storage_pool   = jsondecode(file("tests/gateway.tfvars.json")).storage_pool
    base_volume    = jsondecode(file("tests/gateway.tfvars.json")).base_volume
  }

  assert {
    condition     = contains([for n in libvirt_network.internal : n.name], "olab-core-kafka-monitor-mgmt") && libvirt_network.internal["mgmt"].forward == null
    error_message = "a gateway lab creates its mgmt network, isolated like the other internal networks"
  }

  assert {
    condition = (
      alltrue([for n in libvirt_network.internal : startswith(n.bridge.name, "olab") && length(n.bridge.name) == 11])
      && length(distinct([for n in libvirt_network.internal : n.bridge.name])) == length(libvirt_network.internal)
    )
    error_message = "every internal network has its own 11-character olab bridge name, so libvirt picks no virbrN (#185)"
  }

  assert {
    condition     = libvirt_network.internal["mgmt"].bridge.name == "olab09e2d47"
    error_message = "the bridge name is olab plus 7 hex digits of sha1(\"<deployment>/<network>\"); a rename replaces the network"
  }

  assert {
    condition = alltrue([
      for d in libvirt_domain.vm : d.devices.interfaces[0].source.network.network == "olab-core-kafka-monitor-mgmt" && d.devices.interfaces[0].source.bridge == null
    ])
    error_message = "every mgmt interface attaches to the created mgmt network, not a host bridge"
  }

  assert {
    condition     = length(libvirt_domain.vm["gw"].devices.interfaces) == 2
    error_message = "the gateway domain has mgmt and outside interfaces"
  }

  assert {
    condition     = libvirt_domain.vm["gw"].devices.interfaces[1].source.bridge.bridge == "br1"
    error_message = "the outside interface attaches to the outside bridge"
  }

  assert {
    condition = (
      yamldecode(libvirt_cloudinit_disk.ci["gw"].network_config).ethernets.enp2s0.dhcp4
      && !can(yamldecode(libvirt_cloudinit_disk.ci["gw"].network_config).ethernets.enp2s0.addresses)
    )
    error_message = "the outside NIC takes its address from DHCP"
  }

  assert {
    condition     = !can(yamldecode(libvirt_cloudinit_disk.ci["gw"].network_config).ethernets.enp1s0.routes)
    error_message = "the gateway's mgmt NIC has no default route"
  }

  assert {
    condition     = yamldecode(libvirt_cloudinit_disk.ci["core"].network_config).ethernets.enp1s0.routes[0].via == "198.18.0.1"
    error_message = "lab VMs route through the gateway's mgmt address"
  }

  assert {
    condition = (
      { for f in yamldecode(libvirt_cloudinit_disk.ci["gw"].user_data).write_files : f.path => f.content if f.path != "/etc/apt/apt.conf.d/99olab-no-periodic" }
      == { for f in var.nodes["gw"].gateway_boot.files : f.path => f.content }
    )
    error_message = "the gateway writes exactly the files olab rendered in gateway_boot"
  }

  assert {
    condition     = contains(yamldecode(libvirt_cloudinit_disk.ci["gw"].user_data).packages, "nftables")
    error_message = "the gateway installs nftables"
  }

  assert {
    condition = (
      [for c in yamldecode(libvirt_cloudinit_disk.ci["gw"].user_data).runcmd : join(" ", c)]
      == [
        "sysctl --system",
        "systemctl daemon-reload",
        "systemctl enable --now olab-gateway.service",
        "systemctl restart systemd-resolved",
        "systemctl enable --now qemu-guest-agent",
      ]
    )
    error_message = "the gateway applies forwarding, NAT and DNS before it starts the guest agent"
  }

  assert {
    condition = (
      yamldecode(libvirt_cloudinit_disk.ci["core"].user_data).packages == ["qemu-guest-agent"]
      && length(yamldecode(libvirt_cloudinit_disk.ci["core"].user_data).runcmd) == 1
      && length(yamldecode(libvirt_cloudinit_disk.ci["core"].user_data).write_files) == 1
    )
    error_message = "a node without gateway_boot keeps its plain user data"
  }
}

run "plan_numa" {
  command = plan

  variables {
    # A lab with NUMA placement, kept in sync by tests/test_tofu.py.
    deployment     = jsondecode(file("tests/numa.tfvars.json")).deployment
    nodes          = jsondecode(file("tests/numa.tfvars.json")).nodes
    networks       = jsondecode(file("tests/numa.tfvars.json")).networks
    ssh_public_key = jsondecode(file("tests/numa.tfvars.json")).ssh_public_key
    admin_user     = jsondecode(file("tests/numa.tfvars.json")).admin_user
    libvirt_uri    = jsondecode(file("tests/numa.tfvars.json")).libvirt_uri
    storage_pool   = jsondecode(file("tests/numa.tfvars.json")).storage_pool
    base_volume    = jsondecode(file("tests/numa.tfvars.json")).base_volume
  }

  assert {
    condition     = libvirt_domain.vm["core"].vcpu_cpuset == "4-7"
    error_message = "core's vCPUs are pinned to host node 1's CPUs"
  }

  assert {
    condition     = libvirt_domain.vm["core"].numa_tune.memory.mode == "strict" && libvirt_domain.vm["core"].numa_tune.memory.nodeset == "1"
    error_message = "core's memory is bound to host node 1"
  }

  assert {
    condition     = libvirt_domain.vm["database"].vcpu_cpuset == "0-3" && libvirt_domain.vm["database"].numa_tune.memory.nodeset == "0"
    error_message = "database sits on host node 0"
  }
}
