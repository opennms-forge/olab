# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
# Applies both catalog labs against a mocked provider, so it runs without a vCenter.
# Apply, not plan: the port group ids the NICs reference are only known after apply.
mock_provider "vsphere" {
  # The resource validates scsi_type against a fixed set; a random mock string fails the apply.
  # firmware is an optional input of the data source, so the mock leaves it null.
  override_data {
    target = data.vsphere_virtual_machine.template
    values = {
      guest_id  = "ubuntu64Guest"
      scsi_type = "pvscsi"
    }
  }
}

variables {
  vsphere_password = "mock"
}

run "apply_core_single" {
  command = apply
  variables {
    # Same values the CLI writes to olab.auto.tfvars.json, kept in sync by tests/test_tofu.py.
    deployment       = jsondecode(file("tests/core-single.tfvars.json")).deployment
    nodes            = jsondecode(file("tests/core-single.tfvars.json")).nodes
    networks         = jsondecode(file("tests/core-single.tfvars.json")).networks
    ssh_public_key   = jsondecode(file("tests/core-single.tfvars.json")).ssh_public_key
    admin_user       = jsondecode(file("tests/core-single.tfvars.json")).admin_user
    vsphere_server   = jsondecode(file("tests/core-single.tfvars.json")).vsphere_server
    vsphere_user     = jsondecode(file("tests/core-single.tfvars.json")).vsphere_user
    vsphere_insecure = jsondecode(file("tests/core-single.tfvars.json")).vsphere_insecure
    datacenter       = jsondecode(file("tests/core-single.tfvars.json")).datacenter
    cluster          = jsondecode(file("tests/core-single.tfvars.json")).cluster
    datastore        = jsondecode(file("tests/core-single.tfvars.json")).datastore
    folder           = jsondecode(file("tests/core-single.tfvars.json")).folder
    host             = jsondecode(file("tests/core-single.tfvars.json")).host
    template         = jsondecode(file("tests/core-single.tfvars.json")).template
    switch           = jsondecode(file("tests/core-single.tfvars.json")).switch
  }
  assert {
    condition     = sort([for g in vsphere_distributed_port_group.internal : g.name]) == tolist(["olab-core-single-db", "olab-core-single-sim"])
    error_message = "expected the port groups olab-core-single-db and olab-core-single-sim"
  }
  assert {
    condition     = vsphere_distributed_port_group.internal["db"].vlan_id == 3000 && vsphere_distributed_port_group.internal["sim"].vlan_id == 3001
    error_message = "port groups must carry the allocated VLANs"
  }
  assert {
    condition     = length(vsphere_virtual_machine.vm) == 3
    error_message = "expected three VMs"
  }
  assert {
    condition     = vsphere_virtual_machine.vm["core"].network_interface[0].network_id == data.vsphere_network.mgmt[0].id
    error_message = "NIC 0 must sit on the management port group"
  }
  assert {
    condition     = vsphere_virtual_machine.vm["core"].network_interface[1].network_id == vsphere_distributed_port_group.internal["db"].id
    error_message = "core's second NIC must sit on olab-core-single-db"
  }
  assert {
    condition     = alltrue([for nic in vsphere_virtual_machine.vm["core"].network_interface : nic.adapter_type == "vmxnet3" && nic.use_static_mac])
    error_message = "every NIC is vmxnet3 with a static MAC"
  }
  assert {
    condition     = vsphere_virtual_machine.vm["core"].network_interface[1].mac_address == var.nodes["core"].nics[1].mac
    error_message = "the NIC MAC must be the one the netplan document matches"
  }
  assert {
    condition     = length(data.vsphere_host.host) == 0
    error_message = "without `host` no ESXi host is looked up; the cluster places the VM"
  }
  assert {
    condition     = length(vsphere_virtual_machine.vm["core"].clone[0].customize) == 0
    error_message = "cloud-init owns the guest, no customize block"
  }
  assert {
    condition     = vsphere_virtual_machine.vm["core"].extra_config["guestinfo.userdata.encoding"] == "base64" && vsphere_virtual_machine.vm["core"].extra_config["guestinfo.metadata.encoding"] == "base64"
    error_message = "guestinfo payloads are base64 encoded"
  }
  assert {
    condition     = startswith(base64decode(vsphere_virtual_machine.vm["core"].extra_config["guestinfo.userdata"]), "#cloud-config")
    error_message = "guestinfo.userdata must be a cloud-config document"
  }
  assert {
    condition     = yamldecode(base64decode(vsphere_virtual_machine.vm["core"].extra_config["guestinfo.metadata"]))["local-hostname"] == "core-single-core"
    error_message = "guestinfo.metadata must name the host"
  }
  assert {
    condition     = strcontains(base64decode(yamldecode(base64decode(vsphere_virtual_machine.vm["core"].extra_config["guestinfo.metadata"]))["network"]), var.nodes["core"].nics[1].mac)
    error_message = "the netplan document in metadata must match NICs by MAC"
  }
  assert {
    # A template's own controllers can shift the kernel names; the guest takes the names olab computed.
    condition = alltrue([
      for name, nic in yamldecode(base64decode(yamldecode(base64decode(vsphere_virtual_machine.vm["core"].extra_config["guestinfo.metadata"]))["network"])).ethernets :
      lookup(nic, "set-name", null) == name
    ])
    error_message = "every netplan NIC must be renamed to the name olab computed"
  }
  assert {
    condition     = vsphere_virtual_machine.vm["core"].disk[0].size == 40 && vsphere_virtual_machine.vm["core"].disk[0].thin_provisioned
    error_message = "core gets a thin 40 GiB disk"
  }
  assert {
    condition     = length(vsphere_drs_vm_override.vm) == 0
    error_message = "a lab that is not a measurement must not touch the cluster's DRS configuration"
  }
  assert {
    condition     = !vsphere_virtual_machine.vm["core"].memory_reservation_locked_to_max
    error_message = "a lab that is not a measurement reserves no memory"
  }
  assert {
    condition     = vsphere_virtual_machine.vm["core"].memory_reservation == null
    error_message = "a lab that is not a measurement guarantees no memory"
  }
}

run "apply_core_minion_kafka" {
  command = apply
  variables {
    deployment       = jsondecode(file("tests/core-minion-kafka.tfvars.json")).deployment
    nodes            = jsondecode(file("tests/core-minion-kafka.tfvars.json")).nodes
    networks         = jsondecode(file("tests/core-minion-kafka.tfvars.json")).networks
    ssh_public_key   = jsondecode(file("tests/core-minion-kafka.tfvars.json")).ssh_public_key
    admin_user       = jsondecode(file("tests/core-minion-kafka.tfvars.json")).admin_user
    vsphere_server   = jsondecode(file("tests/core-minion-kafka.tfvars.json")).vsphere_server
    vsphere_user     = jsondecode(file("tests/core-minion-kafka.tfvars.json")).vsphere_user
    vsphere_insecure = jsondecode(file("tests/core-minion-kafka.tfvars.json")).vsphere_insecure
    datacenter       = jsondecode(file("tests/core-minion-kafka.tfvars.json")).datacenter
    cluster          = jsondecode(file("tests/core-minion-kafka.tfvars.json")).cluster
    datastore        = jsondecode(file("tests/core-minion-kafka.tfvars.json")).datastore
    folder           = jsondecode(file("tests/core-minion-kafka.tfvars.json")).folder
    host             = "esx1.example.net"
    template         = jsondecode(file("tests/core-minion-kafka.tfvars.json")).template
    switch           = jsondecode(file("tests/core-minion-kafka.tfvars.json")).switch
  }
  assert {
    condition     = length(vsphere_distributed_port_group.internal) == 3 && length(vsphere_virtual_machine.vm) == 5
    error_message = "expected three port groups and five VMs"
  }
  assert {
    condition     = vsphere_virtual_machine.vm["minion"].network_interface[1].network_id == vsphere_distributed_port_group.internal["msgbus"].id
    error_message = "the minion's second NIC must sit on olab-core-minion-kafka-msgbus"
  }
  assert {
    condition     = alltrue([for vm in vsphere_virtual_machine.vm : alltrue([for k in ["guestinfo.userdata", "guestinfo.userdata.encoding", "guestinfo.metadata", "guestinfo.metadata.encoding"] : contains(keys(vm.extra_config), k)])])
    error_message = "every VM carries the four guestinfo keys"
  }
  assert {
    condition     = vsphere_virtual_machine.vm["minion"].host_system_id == data.vsphere_host.host[0].id
    error_message = "with `host` set every VM is pinned to that host"
  }
  assert {
    condition     = strcontains(base64decode(yamldecode(base64decode(vsphere_virtual_machine.vm["minion"].extra_config["guestinfo.metadata"]))["network"]), "10.42.0.0/16")
    error_message = "the minion's netplan carries the route to the simulated network"
  }
}

run "apply_gateway" {
  command = apply
  variables {
    # A gateway lab with an isolated mgmt network and a DHCP outside NIC, kept in sync by tests/test_tofu.py.
    deployment        = jsondecode(file("tests/gateway.tfvars.json")).deployment
    nodes             = jsondecode(file("tests/gateway.tfvars.json")).nodes
    networks          = jsondecode(file("tests/gateway.tfvars.json")).networks
    ssh_public_key    = jsondecode(file("tests/gateway.tfvars.json")).ssh_public_key
    admin_user        = jsondecode(file("tests/gateway.tfvars.json")).admin_user
    vsphere_server    = jsondecode(file("tests/gateway.tfvars.json")).vsphere_server
    vsphere_user      = jsondecode(file("tests/gateway.tfvars.json")).vsphere_user
    vsphere_insecure  = jsondecode(file("tests/gateway.tfvars.json")).vsphere_insecure
    datacenter        = jsondecode(file("tests/gateway.tfvars.json")).datacenter
    cluster           = jsondecode(file("tests/gateway.tfvars.json")).cluster
    datastore         = jsondecode(file("tests/gateway.tfvars.json")).datastore
    folder            = jsondecode(file("tests/gateway.tfvars.json")).folder
    host              = jsondecode(file("tests/gateway.tfvars.json")).host
    template          = jsondecode(file("tests/gateway.tfvars.json")).template
    switch            = jsondecode(file("tests/gateway.tfvars.json")).switch
    outside_portgroup = jsondecode(file("tests/gateway.tfvars.json")).outside_portgroup
  }
  assert {
    condition     = length(data.vsphere_network.mgmt) == 0
    error_message = "with mgmt in networks no pre-existing mgmt port group is looked up"
  }
  assert {
    condition     = vsphere_distributed_port_group.internal["mgmt"].name == "olab-core-kafka-monitor-mgmt" && vsphere_distributed_port_group.internal["mgmt"].vlan_id == 3000
    error_message = "a gateway lab creates its mgmt port group on the allocated VLAN"
  }
  assert {
    condition     = local.network_ids["mgmt"] == vsphere_distributed_port_group.internal["mgmt"].id
    error_message = "the mgmt network id comes from the created port group"
  }
  assert {
    condition     = alltrue([for vm in vsphere_virtual_machine.vm : vm.network_interface[0].network_id == vsphere_distributed_port_group.internal["mgmt"].id])
    error_message = "every NIC 0 sits on the created mgmt port group"
  }
  assert {
    condition     = length(vsphere_virtual_machine.vm["gw"].network_interface) == 2
    error_message = "the gateway VM has mgmt and outside NICs"
  }
  assert {
    condition     = vsphere_virtual_machine.vm["gw"].network_interface[1].network_id == data.vsphere_network.outside[0].id
    error_message = "the outside NIC sits on the outside port group"
  }
  assert {
    condition     = vsphere_virtual_machine.vm["gw"].wait_for_guest_net_timeout == 5 && vsphere_virtual_machine.vm["core"].wait_for_guest_net_timeout == 0
    error_message = "only the DHCP gateway waits for a guest address"
  }
  assert {
    condition = (
      yamldecode(base64decode(yamldecode(base64decode(vsphere_virtual_machine.vm["gw"].extra_config["guestinfo.metadata"]))["network"])).ethernets.ens192.dhcp4
      && !can(yamldecode(base64decode(yamldecode(base64decode(vsphere_virtual_machine.vm["gw"].extra_config["guestinfo.metadata"]))["network"])).ethernets.ens192.addresses)
    )
    error_message = "the outside NIC takes its address from DHCP"
  }
  assert {
    condition     = !can(yamldecode(base64decode(yamldecode(base64decode(vsphere_virtual_machine.vm["gw"].extra_config["guestinfo.metadata"]))["network"])).ethernets.ens160.routes)
    error_message = "the gateway's mgmt NIC has no default route"
  }
  assert {
    condition     = yamldecode(base64decode(yamldecode(base64decode(vsphere_virtual_machine.vm["core"].extra_config["guestinfo.metadata"]))["network"])).ethernets.ens160.routes[0].via == "198.18.0.1"
    error_message = "lab VMs route through the gateway's mgmt address"
  }
  assert {
    condition     = contains(keys(output.default_address), "gw")
    error_message = "default_address carries the gateway's default-route address"
  }
  assert {
    condition = (
      { for f in yamldecode(base64decode(vsphere_virtual_machine.vm["gw"].extra_config["guestinfo.userdata"])).write_files : f.path => f.content if f.path != "/etc/apt/apt.conf.d/99olab-no-periodic" }
      == { for f in var.nodes["gw"].gateway_boot.files : f.path => f.content }
    )
    error_message = "the gateway writes exactly the files olab rendered in gateway_boot"
  }
  assert {
    condition     = contains(yamldecode(base64decode(vsphere_virtual_machine.vm["gw"].extra_config["guestinfo.userdata"])).packages, "nftables")
    error_message = "the gateway installs nftables"
  }
  assert {
    condition = (
      [for c in yamldecode(base64decode(vsphere_virtual_machine.vm["gw"].extra_config["guestinfo.userdata"])).runcmd : join(" ", c)]
      == [
        "sysctl --system",
        "systemctl daemon-reload",
        "systemctl enable --now olab-gateway.service",
        "systemctl restart systemd-resolved",
      ]
    )
    error_message = "the gateway applies forwarding, NAT and DNS at first boot"
  }
  assert {
    condition = (
      yamldecode(base64decode(vsphere_virtual_machine.vm["core"].extra_config["guestinfo.userdata"])).packages == ["open-vm-tools"]
      && !can(yamldecode(base64decode(vsphere_virtual_machine.vm["core"].extra_config["guestinfo.userdata"])).runcmd)
      && length(yamldecode(base64decode(vsphere_virtual_machine.vm["core"].extra_config["guestinfo.userdata"])).write_files) == 1
    )
    error_message = "a node without gateway_boot keeps its plain user data"
  }
}

run "apply_core_single_measurement" {
  command = apply
  # The same lab as apply_core_single, with the two values a measurement adds. Distinct
  # VM ids: the mock gives every instance the same one, which would make the assertion
  # that each override names its own VM impossible to fail.
  override_resource {
    target = vsphere_virtual_machine.vm["core"]
    values = { id = "vm-core" }
  }
  override_resource {
    target = vsphere_virtual_machine.vm["database"]
    values = { id = "vm-database" }
  }
  override_resource {
    target = vsphere_virtual_machine.vm["nl6"]
    values = { id = "vm-nl6" }
  }
  variables {
    deployment       = jsondecode(file("tests/core-single.tfvars.json")).deployment
    nodes            = jsondecode(file("tests/core-single.tfvars.json")).nodes
    networks         = jsondecode(file("tests/core-single.tfvars.json")).networks
    ssh_public_key   = jsondecode(file("tests/core-single.tfvars.json")).ssh_public_key
    admin_user       = jsondecode(file("tests/core-single.tfvars.json")).admin_user
    vsphere_server   = jsondecode(file("tests/core-single.tfvars.json")).vsphere_server
    vsphere_user     = jsondecode(file("tests/core-single.tfvars.json")).vsphere_user
    vsphere_insecure = jsondecode(file("tests/core-single.tfvars.json")).vsphere_insecure
    datacenter       = jsondecode(file("tests/core-single.tfvars.json")).datacenter
    cluster          = jsondecode(file("tests/core-single.tfvars.json")).cluster
    datastore        = jsondecode(file("tests/core-single.tfvars.json")).datastore
    folder           = jsondecode(file("tests/core-single.tfvars.json")).folder
    template         = jsondecode(file("tests/core-single.tfvars.json")).template
    switch           = jsondecode(file("tests/core-single.tfvars.json")).switch
    host             = "esx1.example.net"
    measurement      = true
  }
  assert {
    condition     = length(vsphere_drs_vm_override.vm) == length(var.nodes)
    error_message = "every VM of a measurement lab needs its own DRS override"
  }
  assert {
    condition     = alltrue([for o in vsphere_drs_vm_override.vm : o.drs_automation_level == "manual"])
    error_message = "DRS may recommend a migration for a measurement lab but not perform one"
  }
  assert {
    condition     = alltrue([for k, o in vsphere_drs_vm_override.vm : o.virtual_machine_id == vsphere_virtual_machine.vm[k].id])
    error_message = "each override must name its own VM"
  }
  assert {
    condition     = alltrue([for vm in vsphere_virtual_machine.vm : vm.memory_reservation_locked_to_max])
    error_message = "a measurement lab reserves all of its memory"
  }
  assert {
    # The lock flag alone is inert: the provider sends it only when the reservation
    # already equals the configured memory, so the reservation is what reserves.
    condition     = alltrue([for vm in vsphere_virtual_machine.vm : vm.memory_reservation == vm.memory])
    error_message = "a measurement lab guarantees its full configured memory"
  }
  assert {
    # The gate refuses a measurement lab without `host`, so the override and the pinned
    # host always appear together; this is the only combination olab can produce.
    condition     = alltrue([for vm in vsphere_virtual_machine.vm : vm.host_system_id == data.vsphere_host.host[0].id])
    error_message = "a measurement lab runs on the ESXi host the config names"
  }
}
