---
sidebar_position: 1
sidebar_label: KVM
---

# Quickstart: KVM

At the end you have OpenNMS Horizon Core, PostgreSQL and the nl6 network simulator running as three VMs on your KVM host.

## Before you start

- Docker on the machine you run olab from.
- SSH access to the host as `root`.
  olab does not use `sudo`.
- libvirt on the host, and `/dev/kvm`.
  On a host that is itself a VM, enable nested virtualization.
- An active storage pool of type `dir`, `fs` or `netfs`.
- A mgmt network with internet access and a free address range.
  Use a Linux bridge on the host, or let olab create a libvirt NAT network in step 3.
  A bridge also needs iproute2 on the host.
- An SSH key pair without a passphrase, with the public key in `root`'s `authorized_keys` on the host.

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
olab web
```

Open the URL it prints, click Provider Configuration and pick KVM in the Provider dropdown at the top.
The steps are Host, SSH access, Pool, Networks, Image and Summary.
Each step checks your values against the host.
Warnings about a missing base image, and about a libvirt network olab is to create, are expected before step 3.
Save writes `~/.config/olab/config.yml`.
The [setup wizard](../reference/commands/web.md#kvm) page has the details, and the [config reference](../reference/configuration/config-file.md#kvm) shows the file.

## 3. Prepare the host

Leave `olab web` running and open a second shell.

```sh
olab prepare --provider kvm
```

This downloads the pinned Ubuntu 26.04 cloud image into the storage pool.
It also creates the mgmt libvirt network as NAT when the config names one that does not exist yet.
Then press Check image on the wizard's Summary step to confirm, and stop `olab web` with Ctrl-C.
[Prepare](../reference/commands/prepare.md#kvm) lists everything it does.

## 4. Bring up the first lab

```sh
olab up -f /opt/olab/catalog/core-single.yml --provider kvm
olab endpoints core-single
```

`olab up` runs its [checks](../reference/commands/check.md#kvm) first, then creates the VMs and configures them.
Its summary prints the OpenNMS URL.
Accept the browser warning for the self-signed certificate and log in with `admin`/`admin`.
`olab endpoints` lists every host with its mgmt address, its lab network addresses and its ports.
Reach a VM over SSH as the user `olab`, with the key from the config.
The host is the SSH jump host.

## 5. Tear it down

```sh
olab down core-single
```

This destroys the VMs, removes the deployment state and frees its addresses.

## Next

- Pick a bigger lab from the [catalog](../build-your-own-lab/catalog.md).
- Read what each config key does in the [config reference](../reference/configuration/config-file.md).
