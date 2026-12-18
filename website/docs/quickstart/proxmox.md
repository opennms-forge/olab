---
sidebar_position: 2
sidebar_label: Proxmox VE
---

# Quickstart: Proxmox VE

At the end you have OpenNMS Horizon Core, PostgreSQL and the nl6 network simulator running as three VMs on your Proxmox VE node.

## Before you start

- Docker on the machine you run olab from.
- SSH access to the node as `root`.
  olab does not use `sudo`.
- An API token with the [Proxmox VE privileges](../reference/configuration/proxmox-privileges.md).
- A bridge for the mgmt network, with internet access and a free address range.
- A bridge that carries VLANs for the lab networks, and a free VLAN range on it.
- Storage for the VM disks, a datastore that holds snippets, and a free range of VM ids.
- An SSH key pair without a passphrase, with the public key in `root`'s `authorized_keys` on the node.

## 1. Install olab

olab ships as a container image, run by a small wrapper script that you download from the release:

```sh
mkdir -p ~/.local/bin
curl -fsSL -o ~/.local/bin/olab https://code.no42.org/no42/olab/releases/download/v0.13.0/olab
chmod 0755 ~/.local/bin/olab
docker login code.no42.org
olab --version
```

## 2. Write the config

```sh
export PROXMOX_VE_API_TOKEN='olab@pve!olab=00000000-0000-0000-0000-000000000000'
olab web
```

Open the URL it prints, click Provider Configuration and pick Proxmox VE in the Provider dropdown at the top.
The steps are Host, API token, SSH access, Node and storage, Networks, VM ids and Summary.
Each step checks your values against the node.
Save writes `~/.config/olab/config.yml`.
The config stores the name of the token variable, never the token.
The [setup wizard](../reference/commands/web.md#proxmox-ve) page has the details, and the [config reference](../reference/configuration/config-file.md#proxmox-ve) shows the file.

## 3. Prepare the host

Leave `olab web` running and open a second shell.
Export the token there as well.

```sh
olab prepare --provider proxmox
```

This downloads the pinned Ubuntu 26.04 cloud image and builds a VM template from it.
It prints the template id.
Press Check template on the wizard's Summary step to store the id in the config, then stop `olab web` with Ctrl-C.
olab never changes the node's networking.
[Prepare](../reference/commands/prepare.md#proxmox-ve) lists everything it does.

## 4. Bring up the first lab

```sh
olab up -f /opt/olab/catalog/core-single.yml --provider proxmox
olab endpoints core-single
```

`olab up` runs its [checks](../reference/commands/check.md#proxmox-ve) first, then creates the VMs and configures them.
Its summary prints the OpenNMS URL.
Accept the browser warning for the self-signed certificate and log in with `admin`/`admin`.
`olab endpoints` lists every host with its mgmt address, its lab network addresses and its ports.
Reach a VM over SSH as the user `olab`, with the key from the config.
The node is the SSH jump host.

## 5. Tear it down

```sh
olab down core-single
```

This destroys the VMs, removes the deployment state and frees its addresses.

## Next

- Pick a bigger lab from the [catalog](../build-your-own-lab/catalog.md).
- Read what each config key does in the [config reference](../reference/configuration/config-file.md).
