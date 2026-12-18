---
sidebar_position: 3
sidebar_label: vSphere (vCenter)
---

# Quickstart: vSphere (vCenter)

At the end you have OpenNMS Horizon Core, PostgreSQL and the nl6 network simulator running as three VMs in your vSphere cluster.

## Before you start

- Docker on the machine you run olab from.
- A vCenter user with the [vSphere privileges](../reference/configuration/vsphere-privileges.md).
- A datacenter, a cluster and a datastore for the VMs.
- A port group for the mgmt network, with internet access and a free address range.
- A distributed switch whose uplinks trunk a free VLAN range for the lab networks.
- A jump host of yours on the mgmt network.
  olab reaches the lab VMs through it.
- An SSH key pair without a passphrase, with the public key in `authorized_keys` on the jump host.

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
export VSPHERE_PASSWORD='the password'
olab web
```

Open the URL it prints, click Provider Configuration and pick vSphere in the Provider dropdown at the top.
The steps are Host, Password, SSH access, Placement, Networks, Template and Summary.
Each step checks your values against vCenter.
Warnings about a missing folder and template are expected before step 3.
Save writes `~/.config/olab/config.yml`.
The config stores the name of the password variable, never the password.
The [setup wizard](../reference/commands/web.md#vsphere) page has the details, and the [config reference](../reference/configuration/config-file.md#vsphere) shows the file.

## 3. Prepare the host

Leave `olab web` running and open a second shell.
Export the password there as well.

```sh
olab prepare --provider vmware
```

This creates the VM folder, deploys the pinned Ubuntu 26.04 cloud image as a template and prints its name.
Press Check template on the wizard's Summary step to confirm it, then stop `olab web` with Ctrl-C.
It uploads the image straight to an ESXi host, so your machine must reach the hosts on TCP 443.
`olab prepare` has not completed against a real vCenter yet, see [known limitations](../operations/known-limitations.md).
If it fails, use an existing Ubuntu 26.04 cloud-init template without vApp configuration.
Set its name as `template` and create the VM folder by hand.
[Prepare](../reference/commands/prepare.md#vsphere) lists everything it does.

## 4. Bring up the first lab

```sh
olab up -f /opt/olab/catalog/core-single.yml --provider vmware
olab endpoints core-single
```

`olab up` runs its [checks](../reference/commands/check.md#vsphere) first, then creates the VMs and configures them.
Its summary prints the OpenNMS URL.
Accept the browser warning for the self-signed certificate and log in with `admin`/`admin`.
`olab endpoints` lists every host with its mgmt address, its lab network addresses and its ports.
Reach a VM over SSH as the user `olab`, with the key from the config.
Your jump host is the SSH jump host.

## 5. Tear it down

```sh
olab down core-single
```

This destroys the VMs, removes the deployment state and frees its addresses.

## Next

- Pick a bigger lab from the [catalog](../build-your-own-lab/catalog.md).
- Read what each config key does in the [config reference](../reference/configuration/config-file.md).
