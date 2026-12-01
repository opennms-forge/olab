# olab

[![CI](https://code.no42.org/no42/olab/badges/workflows/ci.yml/badge.svg?branch=main)](https://code.no42.org/no42/olab/actions?workflow=ci.yml)
[![Release](https://code.no42.org/no42/olab/badges/release.svg)](https://code.no42.org/no42/olab/releases/latest)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

olab brings OpenNMS labs up on a Proxmox VE host, a KVM host or VMware vSphere and tears them down again.
You describe a lab in a small YAML spec: which components, which versions, which sizes and which networks.
olab creates the VMs with OpenTofu, configures them with the `indigo423.opennms` and `labmonkeys.nl6` Ansible collections, and writes an endpoints file that tells you where everything is.
olab ships as a container image, so the only thing you install on your machine is Docker and a small wrapper script.

## Prerequisites

- Docker on the machine you run olab from.
- A Proxmox VE or KVM/libvirt host that you can reach over SSH as `root`, or a vCenter Server.
  On vSphere, labs without a gateway also need a jump host of yours on the management network.
  olab does not use `become`, and a stock Proxmox VE has no `sudo`.
- For Proxmox, an API token for the Proxmox API.
  For vSphere, a vCenter user and its password.
- A management network with internet access.
  Each VM installs packages through cloud-init at first boot.
- An SSH key pair without a passphrase.
  The container has no ssh-agent, so olab reads the private key file directly.
  Its public key must be in `root`'s `authorized_keys` on the hypervisor.
  On vSphere, it goes on the jump host instead, when you use one.

## Install the wrapper

The wrapper `bin/olab` runs the olab image with your config, your state and the current directory mounted.
Copy it onto your `PATH` from a checkout of this repository:

```sh
mkdir -p ~/.local/bin
install -m 0755 bin/olab ~/.local/bin/olab
```

The wrapper runs `code.no42.org/no42/olab` with the tag it was released with, for `linux/amd64` and `linux/arm64`.
The registry is private, so log in once before the first pull:

```sh
docker login code.no42.org
olab --version
```

To run your own changes, `make image` builds the image from the checkout.
Its tag is the `git describe` version, which `make print-VERSION` prints, for example `0.1.0-21-g6e96cec`.
Run the wrapper with `OLAB_VERSION=<that tag> olab …` to use it.

The wrapper mounts the current directory at `/work` in the container.
The container runs as your user, so the files olab writes belong to you.
Earlier releases ran it as `root`.
On a Linux host, take over state those versions wrote once:

```sh
sudo chown -R "$(id -u):$(id -g)" ~/.local/share/olab
```
Run olab from the directory that holds your spec files, and keep post-deploy playbooks below it.

## First host

On a new Proxmox, KVM or vSphere host, let `olab web` write the config.
Run it with no config:

```sh
olab web
```

It prints a `/setup` URL, by default `http://127.0.0.1:8480/setup`.
Open it in a browser and pick the hypervisor in the Host step.
For Proxmox, the page walks through seven steps: Host, API token, SSH access, Node and storage, Networks, VM ids, and Save.
For KVM, it walks through six: Host, SSH access, Pool, Networks, Image, and Save.
For vSphere, it walks through seven: Host, Password, SSH access, Placement, Networks, Template, and Save.
Each step checks its values against the host and says what to fix when a check fails.
Next stays disabled until the step's check passes.
A warning does not block it.
Save writes `~/.config/olab/config.yml`.
When the file exists, Save shows the diff first and keeps the old file next to it as `config.yml.<timestamp>`.
Save keeps the file's `default_provider`, so editing the other hypervisor does not change what a plain `olab up` targets.

On Proxmox, the page needs the API token once.
Paste it in the API token step, or export `PROXMOX_VE_API_TOKEN` before `olab web` and the step skips the paste.
`olab web` keeps the token in memory for the session and never writes it to a file.
The config stores only the name of the variable that holds it.
`olab web` binds the token to the endpoint the config names and sends it nowhere else.

After Save on Proxmox, the page prints the `export` line for the token, `olab prepare` and a first `olab up`.
Run them in the shell you run olab from.
Check template finds the template VM that `olab prepare` built and saves its id in the config.

On KVM, the checks run `virsh` and `ip` on the host over SSH.
The host needs libvirt installed, and iproute2 when the mgmt or outside network is a bridge.
A host without `/dev/kvm` fails the SSH access step.
olab defines KVM domains with a host-passthrough CPU, which libvirt refuses without acceleration.
Enable virtualization in the firmware, or nested virtualization when the host is itself a VM.
A libvirt network or storage pool that exists but is not active fails, with the `virsh net-start` or `virsh pool-start` command to run.
The mgmt network is either a Linux bridge on the host, such as `br0`, or a libvirt network, such as `olab-mgmt`.
For a bridge, the Networks step prefills the cidr from the bridge's address and the gateway from the host's default route on it.
`olab prepare --provider kvm` creates a libvirt network that does not exist yet as a NAT network, with the cidr and gateway from the config.
It also downloads the base image into the storage pool.
`olab prepare` reads the saved config, so it runs after Save.
Until it has run, the Networks step warns about a missing libvirt network and the Image step warns that the base image is not in the pool.
Neither warning blocks Next.
After Save, the page prints `olab prepare --provider kvm` and a first `olab up`.
Check image looks for the base image in the pool once `olab prepare` has run.

On vSphere, the page needs the vCenter password once.
Paste it in the Password step, or export the variable named in `password_env` before `olab web` and the step skips the paste.
`olab web` keeps it in memory for the session, bound to the vCenter server it was pasted for, and never writes it to a file.
The config stores only `password_env`, the name of the variable that holds it, `VSPHERE_PASSWORD` by default.
The jump host is a machine of yours on the management network, as `user@host`.
olab reaches the lab VMs through it, and the Networks step pings over it.
Leave the field empty when every lab on this vCenter has a gateway your machine can reach.
The SSH step then checks the key pair, and the Networks step skips the ping. Both warn that only labs with a gateway can run.
vCenter itself needs no SSH.
`olab prepare --provider vmware` creates the VM folder and deploys the template.
It reads the saved config, so it runs after Save.
Until it has run, the Placement step warns that the folder does not exist yet and the Template step warns that the template is not deployed yet.
Neither warning blocks Next.
After Save, the page prints the `export` line for the password, `olab prepare --provider vmware` and a first `olab up`.
Check template looks for the template once `olab prepare` has run and saves its name in the config.

The vCenter user needs these privileges:

- `Datastore.AllocateSpace`
- `Datastore.Browse`
- `DVPortgroup.Create`
- `DVPortgroup.Delete`
- `DVPortgroup.Modify`
- `Folder.Create`
- `Network.Assign`
- `Resource.AssignVMToPool`
- `vApp.ApplicationConfig`
- `vApp.Import`
- `VirtualMachine.Config.AddNewDisk`
- `VirtualMachine.Config.AddRemoveDevice`
- `VirtualMachine.Config.AdvancedConfig`
- `VirtualMachine.Config.CPUCount`
- `VirtualMachine.Config.DiskExtend`
- `VirtualMachine.Config.EditDevice`
- `VirtualMachine.Config.Memory`
- `VirtualMachine.Config.Settings`
- `VirtualMachine.Interact.PowerOff`
- `VirtualMachine.Interact.PowerOn`
- `VirtualMachine.Inventory.Create`
- `VirtualMachine.Inventory.CreateFromExisting`
- `VirtualMachine.Inventory.Delete`
- `VirtualMachine.Provisioning.Clone`
- `VirtualMachine.Provisioning.DeployTemplate`
- `VirtualMachine.Provisioning.MarkAsTemplate`

These are the privilege ids the Password step checks on the vCenter root object.
When one is missing, the check names it.
Set them up in the vSphere Client:

1. **Administration → Single Sign On → Users and Groups → Users → Add**: user `olab` in the `vsphere.local` domain.
   This creates `olab@vsphere.local`.
2. **Administration → Access Control → Roles → New**: a role named `olab` with the privileges above.
3. Grant the role to `olab@vsphere.local` on the root object with **Propagate to children** on.
   Use **Administration → Access Control → Global Permissions → Add**, or **Permissions → Add** on the vCenter Server in the inventory.

On every hypervisor, Rehearse runs `tofu plan` for one VM against the host.
It creates nothing and takes tens of seconds.

For `web` only, the wrapper mounts `~/.config/olab` writable and `~/.ssh` read-only.
The page needs them to write the config and to run its SSH checks with your key.
Every other command gets the config read-only.

## Configure olab

Write `~/.config/olab/config.yml`, or let `olab web` write it as described in [First host](#first-host).
Start from [docs/config.example.yml](docs/config.example.yml) and keep only the provider you use.
The config names your SSH keys, the hypervisor, its storage, the management network and an address range olab may hand out.
It never holds the Proxmox token itself.
`api_token_env` names the environment variable that holds it:

```sh
export PROXMOX_VE_API_TOKEN='olab@pve!olab=00000000-0000-0000-0000-000000000000'
```

The token needs these privileges on path `/`:

- `VM.Allocate`
- `VM.Clone`
- `VM.Config.CDROM`
- `VM.Config.CPU`
- `VM.Config.Cloudinit`
- `VM.Config.Disk`
- `VM.Config.HWType`
- `VM.Config.Memory`
- `VM.Config.Network`
- `VM.Config.Options`
- `VM.Audit`
- `VM.GuestAgent.Audit`
- `VM.PowerMgmt`
- `Datastore.Allocate`
- `Datastore.AllocateSpace`
- `Datastore.AllocateTemplate`
- `Datastore.Audit`
- `SDN.Use`
- `Sys.Audit`

Proxmox VE 9 removed `VM.Monitor`.
`VM.GuestAgent.Audit` replaces it for the guest-agent reads that tell the provider each VM's addresses.
On Proxmox VE 8, grant `VM.Monitor` instead of `VM.GuestAgent.Audit`.
Create the token in the Proxmox web interface:

1. **Datacenter → Permissions → Users → Add**: user name `olab`, realm `pve`.
   This creates `olab@pve`.
2. **Datacenter → Permissions → Roles → Create**: a role named `olab` with the privileges above.
3. **Datacenter → Permissions → Add → User Permission**: path `/`, user `olab@pve`, role `olab`.
4. **Datacenter → Permissions → API Tokens → Add**: user `olab@pve`, token ID `olab`, **Privilege Separation** off.
   Proxmox shows the secret once.
   The token is `olab@pve!olab=` followed by that secret.

With privilege separation off, the token has the privileges of its user.

Internal lab networks get their addresses from `internal.cidr`, which defaults to `198.18.0.0/16`.
Each lab network takes the next `/24` of that block, so the first one is `198.18.0.0/24`.
Set a different block when `198.18.0.0/16` already exists on your network.
It must be a `/24` or shorter.
`olab up` refuses a lab network that overlaps `mgmt.cidr` or holds a mgmt DNS server.
A changed block applies to new labs only.
Run `olab down` and `olab up` to move a lab that already exists.

## NUMA placement

Use this on a multi-socket host when you want repeatable benchmark runs.
olab then pins each VM to the CPUs and memory of one host NUMA node.
Add a `numa` list to the Proxmox or KVM provider config.
The position in the list is the host node id, and `memory_gib` is the memory of that node:

```yaml
providers:
  proxmox:
    numa:
      - {cpus: "0-3", memory_gib: 32}
      - {cpus: "4-7", memory_gib: 32}
```

`olab prepare` prints the lines to copy from the host.
The VMs of a lab spread over the nodes.
A node whose free memory still fits the VM is preferred, then the node with the most free vCPUs.
Labs already up on the same host count against the nodes they use.
A VM with more vCPUs or memory than one node is refused before anything is created.
Placement is fixed at the first `olab up`.
A changed `numa` list does nothing to a lab that is up.
Run `olab down` and `olab up` to place it again.
On KVM the pinning is part of the domain definition.
On Proxmox the VM's memory is bound to the node by its guest NUMA topology, and `olab up` pins the vCPU threads from the host with `taskset` over the jump host after the VMs are created, because Proxmox VE accepts its own `affinity` option only from `root@pam` with a password.
That pinning is not in the VM config: a VM stopped and started from the Proxmox side runs unpinned until the next `olab up`, which pins it again.
`olab up` and `olab show` print a `numa node` line per VM.

## Prepare the host

Run this once per hypervisor:

```sh
olab prepare
```

It downloads the pinned Ubuntu 26.04 cloud image to the host.
On Proxmox it creates a VM template from it and prints the template id.
Put that id into the config as `providers.proxmox.template_vm_id`.
On KVM it creates the `mgmt.network` libvirt network as NAT when you set one and it does not exist yet.
When olab creates it, its bridge is named `olab` plus 7 hex digits of the SHA-1 of the network name, so `ip link` shows it as olab's.
A network that already exists keeps its bridge.
`olab prepare` never changes host networking on Proxmox, so the bridges in the config must already exist.

On VMware vSphere, `olab prepare --provider vmware` runs from your machine against vCenter.
It creates the VM folder, deploys the same Ubuntu release as an OVA, removes the OVA's vApp configuration so clones read cloud-init from guestinfo, marks the VM as a template and prints its name.
Put that name into the config as `providers.vmware.template`.
vSphere needs, before you start: a distributed switch whose uplinks trunk every VLAN in `internal.vlan_range` (or set `host` to keep each lab on one ESXi host), an existing port group for `mgmt`, and a vCenter user with the privileges listed in [First host](#first-host).
The password comes from the environment variable named in `password_env`.
Set `jump_host` to a host of yours on the management network for labs without a gateway or with external hosts.
Leave it out when every lab has a gateway whose outside address your machine reaches: `olab up` then refuses a spec without a gateway or with external hosts.

## Bring up the first lab

`catalog/core-single.yml` runs PostgreSQL 18, OpenNMS Horizon Core 36.0.6 and the nl6 network simulator:

```sh
olab validate -f catalog/core-single.yml
olab up -f catalog/core-single.yml
```

The image carries the same file as `/opt/olab/catalog/core-single.yml`, so `olab up -f /opt/olab/catalog/core-single.yml` works from any directory.
`olab up` prints a summary when it is done.
Run `olab up` again to re-apply a spec, for example after changing a version or `vars`.
Changing the components, their `count` or their networks needs `olab down` first.

To check the config against the host without bringing anything up, run:

```sh
olab check
```

It covers Proxmox, KVM and vSphere.
It prints one line per check: `ok`, `warn` or `FAIL`, then the config key and a message.
It exits 1 when a check fails.
A warning, such as an address in the mgmt range that answers ping, does not fail it.
`olab up` runs the same deterministic checks every time before it creates anything.
It leaves out the ping sweep and the VM id listing, which only warn.
On a failure it stops with an error that names the config key to fix, for example `olab: error: providers.proxmox.node: check failed: node pve not found, the host has pve1`.
On KVM, the checks run over SSH to the jump host.
The gate checks that SSH works, that `virsh` answers, that `/dev/kvm` exists, that the storage pool exists and is active, that the mgmt bridge or active libvirt network exists, that the outside bridge or active network exists when one is set, and that the base image is in the pool.
It tests a bridge under `/sys/class/net`, so it needs no iproute2.
A missing mgmt network or base image fails it with a hint to run `olab prepare --provider kvm`.
On vSphere, the gate checks that SSH to the jump host works, or that the private key exists when no jump host is set.
It then checks that the vSphere API answers, that the login works, and that the datacenter, cluster and datastore exist.
It then checks that the ESXi host is in the cluster when `host` is set, that the distributed switch and the mgmt port group exist, that the outside port group exists when one is set, and that the VM folder and the template exist.
A missing folder or template fails it with a hint to run `olab prepare --provider vmware`.
So does a template that is still a plain VM.
The password comes from the variable named in `password_env`.

`catalog/core-minion-kafka.yml` adds Kafka and a Minion: Core and Minion talk over Kafka on their own network, and the Minion reaches the nl6 devices at a remote site.
It comes up connected but empty; create a requisition in the `minion` location to start polling.

`catalog/core-kafka-monitor.yml` adds a monitoring VM to that lab.
It serves Grafana, Prometheus, Pyroscope and, for what the lab has, OpenNMS, nl6, Kafka and pgAdmin, all behind one HTTPS address on the mgmt network.

`catalog/core-kafka-gateway.yml` is the same lab with a gateway.
The lab sits on its own isolated mgmt network and everything enters through the gateway.
It needs an `outside` network in the provider config, see [Gateway](#gateway).

## Gateway

A spec may hold one component of kind `gateway`.
It is the way into and out of the lab.
It has an outside NIC, NAT for the lab, the SSH jump host, the outside firewall and a Traefik reverse proxy that serves the lab over HTTPS.
A gateway has no `networks`.
It sits on the lab's mgmt network and its outside network only.

A lab with a gateway gets an isolated mgmt network.
olab takes a /24 and a VLAN for it from `internal.cidr` and `internal.vlan_range`, as it does for `db` and `msgbus`.
The gateway is `.1` on that network.
Every other VM uses the gateway as its default gateway and its only nameserver.
The provider's mgmt network is not used, so nothing outside the lab sits on the lab's mgmt network.
A lab without a gateway keeps the routed mgmt network and the provider `jump_host`.

The gateway has one extra NIC, last in order, on a network of yours.
Name it in the provider config:

```yaml
providers:
  proxmox:
    outside: {bridge: vmbr2, vlan: 20}   # KVM: {bridge: br1} or {network: name}; vSphere: {portgroup: PG-LAB-OUT}
```

`olab up` refuses a gateway spec when the provider has no `outside`.
The spec says how the gateway gets its address, with `address: dhcp` or a CIDR plus `gateway` and `dns`.
`gateway` and `dns` are ignored with `dhcp`.
A fixed address must not overlap the lab's mgmt network or the internal block, and must not fall in the provider mgmt `range`.
It may fall in the provider mgmt `cidr`, so the outside network may be the mgmt network itself.
Inside the provider mgmt `cidr` it must not be the network or broadcast address, the mgmt `gateway` or a mgmt `dns` server.
The default route goes out that NIC.
The outside network must give the gateway internet access.
It needs it for apt, the guest agent and image pulls.
olab learns a DHCP address after `tofu apply` and looks it up again on every `olab up`.

```yaml
gw:
  kind: gateway
  version: "1"
  size: c1-m1
  outside: {address: dhcp}
```

The gateway routes the lab from its first boot.
Cloud-init sets up IP forwarding, NAT and the DNS stub before Ansible runs.
`olab up` applies the gateway first and waits until cloud-init is done and `olab-gateway.service` is active.
Then it applies the other components.

olab reaches the gateway directly on its outside address and every other VM through it.
The `jump_host` in the endpoints is `olab@<outside address>`.
`olab web` shows a direct ssh line for the gateway.
Adding or removing a gateway on a running lab needs `olab down` first.

The gateway's Traefik is the lab's HTTPS entry, with a self-signed certificate.
It routes `/opennms` and nl6 itself.
When the lab has a monitoring VM, it forwards `/grafana`, `/prometheus` and `/pyroscope` to the monitor's Traefik.
It also forwards `/kafka` when the lab has Kafka and `/pgadmin` when the lab has PostgreSQL.
The endpoints file gives the gateway host an `outside` address.
`olab up` prints the gateway's outside address and one URL per line, all on that address.
Logins stay on the monitor entry, see [Monitoring VM](#monitoring-vm).
Nothing is forwarded from the outside network into the lab.

Use an outside network you trust.
Only tcp 22, 80 and 443 reach the gateway from the outside network, plus established traffic, ICMP and DHCP.
The gateway also hardens sshd.

External hosts work with a limit in a gateway lab.
Lab VMs reach them through NAT, so the source address is the gateway's outside address.
They cannot reach lab VMs.
olab and Ansible reach them through the provider `jump_host`.

### Moving from 0.6.0

olab 0.7.0 moved `outside` from the `monitoring` component to a `gateway` component.
A spec that keeps `outside` on a monitor fails validation.
Bring a 0.6.0 lab down with 0.6.0 and up again with 0.7.0.

```yaml
# 0.6.0
monitor:
  kind: monitoring
  version: "1"
  size: c2-m4
  networks: [db, msgbus]
  outside: {address: dhcp}

# 0.7.0
monitor:
  kind: monitoring
  version: "1"
  size: c2-m4
  networks: [db, msgbus]
gw: {kind: gateway, version: "1", size: c1-m1, outside: {address: dhcp}}
```

## Monitoring VM

A spec may hold one component of kind `monitoring`.
It is a VM with Grafana, Prometheus, Pyroscope and a Traefik reverse proxy.
pgAdmin, Kafka and OpenNMS and nl6 links appear when the lab has those components.
The monitor does not join networks on its own.
List the networks it shares with PostgreSQL and Kafka, for example `networks: [db, msgbus]`.
A lab with a Kafka or PostgreSQL that the monitor shares no network with fails validation.
The monitor has no outside NIC.
Internet access comes from the mgmt network, or from the gateway in a gateway lab.

In a routed lab the endpoints file gives the monitor component a `urls` map and a `logins` map, with URLs on its mgmt address.
In a gateway lab the `urls` map sits on the gateway component, with URLs on its outside address, and the monitor keeps the `logins` map.
A lab without either gives the Core component a `urls` map with one entry, `opennms`, on its mgmt address and port 8443.
`olab up` prints one URL per line.
Log in to Grafana as `admin` and to pgAdmin as `admin@olab.lab`.
Read their passwords from `grafana_admin_password` and `pgadmin_admin_password` in the deployment's `secrets.json`.
Prometheus, Pyroscope and Kafbat have no login.
Prometheus accepts remote writes, and Kafbat can change topics and messages.
OpenNMS uses `admin`/`admin`.
Every web tool sits behind Traefik on HTTPS with a self-signed certificate.
Prometheus scrapes the JMX exporter on Core and Minion at port 9299, whenever the lab has a monitoring VM.
The `jmx` job labels targets `app=core` or `app=minion`, as the Grafana dashboards expect.

## Read the endpoints

```sh
olab show                         # all deployments
olab show core-single             # one deployment
olab endpoints core-single        # JSON
olab endpoints core-single --format yaml
```

The endpoints file lists every host with its management address, its internal network addresses and its ports.
The VMs sit behind the hypervisor, so reach them through the `jump_host` from the config, for example `ssh -i ~/.ssh/id_ed25519 -J root@pve.example.net olab@192.0.2.101`.
The `-i` names `ssh_private_key` from the config: the VMs trust that key only, so without it ssh offers your default identities and the VM answers `Permission denied (publickey)`.
`jump_host` must be the Proxmox node named in `node`.
In a gateway lab the jump host is the gateway instead, see [Gateway](#gateway).
The template is built where `prepare` connects, and clones use local storage.
olab also keeps the file at `~/.local/share/olab/deployments/core-single/endpoints.json`.

## See the lab in a browser

```sh
olab web                          # opens on the first deployment
olab web core-single              # opens on core-single
olab web --port 9000
```

`olab web` serves a page that draws a deployment as a wiring diagram.
The management network is a bar on top and each lab network is a colored bar below.
Each VM is a card with its kind, version, vCPU, memory and disk, joined to every network it is on with its address there.
In a gateway lab the mgmt bar is the lab's isolated network, and the gateway has its own ssh line to its outside address.
An outside bar above mgmt joins the gateway at its outside address and is labelled with the provider's `outside` bridge, network or port group.
A dashed box labelled External Access frames the outside bar, and one labelled Isolated Lab frames the VMs and the internal networks, with mgmt inside it in a gateway lab.
Click a card for its ports and a ready-to-copy `ssh -J` command.
External hosts are dashed cards.
A picker switches between deployments.
The Host config link in the header opens the config wizard at `/setup` in edit mode, prefilled from the config, on the first step whose check fails.
When there is no usable config or no deployment yet, `olab web` prints the `/setup` URL instead, `http://127.0.0.1:8480/setup` by default.
See [First host](#first-host).

Below the diagram, an Applications table lists the lab's web apps with their URL and login.
The rows follow the URLs in the endpoints file, through the gateway or the monitoring VM.
A lab without either lists OpenNMS over HTTPS on the Core's mgmt address, port 8443, with a self-signed certificate.
Passwords show as dots until you click Show or Copy.
OpenNMS keeps its default `admin` password, and the Grafana and pgAdmin passwords come from the deployment's `secrets.json`.
Open starts the app in a new tab.

Open the URL it prints, by default `http://127.0.0.1:8480/`.
The wrapper publishes the port on `127.0.0.1` only.
Anyone who can reach the port can read the lab's passwords, so set `OLAB_WEB_BIND` to another address only on a network you trust.
olab web answers only requests addressed to an IP address, `localhost` or the machine's host name, and refuses other names with 403, so a page on another domain cannot read it through DNS rebinding.
Press Ctrl-C to stop it.

The page draws what olab recorded at `olab up`, from the files in the deployment's state directory.
It does not ask the hypervisor, so a VM that was stopped or deleted by hand still shows.
Reload the page after an `up` or `down`.

## Tear it down

```sh
olab down core-single
```

`down` destroys the VMs, removes the deployment state and frees its addresses.
It also works on a deployment whose `up` failed halfway.

## Customize a lab

Copy a catalog spec next to your experiment and change it.
The field reference is [docs/spec-reference.md](docs/spec-reference.md).
Catalog specs follow the slug scheme of the [opennms-benchmark deployments](https://github.com/opennms-forge/opennms-benchmark/tree/main/deployments): `<focus>-<shape>`.
The focus is the component that sets the topology apart, such as `vm`, `mimir` or `es`, or `core` when none does.
The shape is `single`, `min`, `ha` or `cluster`.
The file name matches the spec's `name`.
olab offers three hooks, and olab code never changes for one lab.

**Component vars** are passed to the collection role of that component:

```yaml
components:
  core:
    kind: opennms-core
    version: "36.0.6"
    size: c4-m16
    networks: [db, sim]
    vars:
      opennms_jvm_conf: {JAVA_HEAP_SIZE: 8192}
```

Kafka downloads its release from archive.apache.org.
olab retries the download for about six minutes, then fails with the URL.
A re-run is safe, and a broker that already has Kafka downloads nothing.
To use a mirror, set `kafka_url` on the Kafka component:

```yaml
  kafka:
    kind: kafka
    version: "4.4.0"
    size: c2-m4
    networks: [msgbus]
    vars:
      kafka_url: https://downloads.apache.org/kafka/4.4.0/kafka_2.13-4.4.0.tgz
```

**Post-deploy playbooks** are your own playbooks.
olab runs them after its own deployment, against the same inventory.
Paths are relative to the spec file.
Each playbook gets `olab_endpoints_file` with the path of the endpoints file.
Inside the container `~` is a container-local directory, so a playbook refers to files on your machine by absolute paths below the spec file's directory.

```yaml
post_deploy:
  - playbooks/prometheus-scrape.yml
```

**External hosts** are machines olab adds to the inventory and the endpoints file but never creates or destroys:

```yaml
external:
  loadgen:
    address: 192.0.2.50
    user: ubuntu
    groups: [loadgen]
    vars: {loadgen_threads: 8}
```

## Pin the olab version

The wrapper runs the image tag from the first of these that is set:

1. the `OLAB_VERSION` environment variable,
2. a `.olab-version` file in the current directory,
3. the version the wrapper was released with.

Commit a `.olab-version` next to an experiment's spec, and a later rerun uses the same olab:

```sh
echo 0.1.0 > .olab-version
```

## Known limitations

- On vSphere, `olab prepare` has not completed against a real vCenter.
  It uploads the OVA disk straight to an ESXi host, so the controller must reach the hosts on TCP 443, not only vCenter.
  An existing Ubuntu 26.04 cloud-init template without vApp configuration works in its place.
- On KVM, olab does not verify the hypervisor's SSH host key for the libvirt connection.
  The libvirt provider only supports `known_hosts_verify=ignore`.
- Passphrase-protected SSH keys do not work, because the container has no ssh-agent.
- Nodes install the QEMU guest agent through cloud-init at first boot, so the first boot needs internet access and takes a few minutes longer.
- The wrapper always uses `~/.config/olab` and `~/.local/share/olab`.
  It ignores `OLAB_CONFIG` and `OLAB_STATE_DIR` set on the host.
- `ssh_private_key` and `ssh_public_key` must be absolute paths or start with `~/`.
- A VM larger than one NUMA node cannot be pinned.
  olab refuses it instead of splitting it.
- A config saved by the wizard loses its comments, because the wizard rewrites the file.
  The diff before Save shows it, and the backup keeps the old text.

## Development

olab follows the no42 ci-standard: the Makefile is the only interface, locally and in CI.
Install [mise](https://mise.run), then run `make setup`; it installs the pinned tools from `mise.toml`, the Python environment from `uv.lock`, OpenTofu and the collections.
Run `make help` for the development targets.
`make check` runs the format check, lint, tests and the wheel build, as the CI gate does.
`make image` builds the container image and `make image-smoke` checks it.
See `docs/design.md` for the design.

`make check-identifiers` rejects lab hostnames matching the regexes in `$OLAB_DENYLIST`, one per line.
Set `OLAB_DENYLIST` as a repository secret for CI and keep the patterns in `~/.config/olab/denylist` locally.
Never commit the patterns.

[CONTRIBUTING.md](CONTRIBUTING.md) describes how to propose a change, and [RELEASING.md](RELEASING.md) how a release is cut.
Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## License

olab is licensed under the [Apache License 2.0](LICENSE).
