---
sidebar_position: 2
---

# Setup wizard

`olab web` with no config serves a setup page that writes the config for you.

```sh
olab web
```

It prints a `/setup` URL, by default `http://127.0.0.1:8480/setup`.
Open it in a browser and pick the hypervisor in the Host step.
Each step checks its values against the host and says what to fix when a check fails.
Next stays disabled until the step's check passes.
A warning does not block it.

## Proxmox VE

The steps are Host, API token, SSH access, Node and storage, Networks, VM ids and Save.

The page needs the API token once.
Paste it in the API token step, or export `PROXMOX_VE_API_TOKEN` before `olab web` and the step skips the paste.
`olab web` keeps the token in memory for the session and never writes it to a file.
The config stores only the name of the variable that holds it.
`olab web` binds the token to the endpoint the config names and sends it nowhere else.

After Save, the page prints the `export` line for the token, `olab prepare` and a first `olab up`.
Run them in the shell you run olab from.
Check template then finds the template VM that `olab prepare` built and saves its id in the config.

## KVM

The steps are Host, SSH access, Pool, Networks, Image and Save.

The checks run `virsh` and `ip` on the host over SSH.
The host needs libvirt installed, and iproute2 when the mgmt or outside network is a bridge.
A host without `/dev/kvm` fails the SSH access step.
olab defines the domains with a host-passthrough CPU, which libvirt refuses without acceleration.
Enable virtualization in the firmware, or nested virtualization when the host is itself a VM.
A libvirt network or storage pool that exists but is not active fails, with the `virsh net-start` or `virsh pool-start` command to run.

The mgmt network is either a Linux bridge on the host, such as `br0`, or a libvirt network, such as `olab-mgmt`.
For a bridge, the Networks step prefills the cidr from the bridge's address and the gateway from the host's default route on it.

`olab prepare --provider kvm` reads the saved config, so it runs after Save.
Until it has run, the Networks step warns about a missing libvirt network and the Image step warns that the base image is not in the pool.
After Save, the page prints `olab prepare --provider kvm` and a first `olab up`.
Check image then looks for the base image in the pool.

## vSphere

The steps are Host, Password, SSH access, Placement, Networks, Template and Save.

The page needs the vCenter password once.
Paste it in the Password step, or export the variable named in `password_env` before `olab web` and the step skips the paste.
`olab web` keeps it in memory for the session, bound to the vCenter server it was pasted for, and never writes it to a file.
The config stores only `password_env`, which is `VSPHERE_PASSWORD` by default.
The Password step checks the user's privileges on the vCenter root object and names a missing one.

The jump host is a machine of yours on the mgmt network, as `user@host`.
olab reaches the lab VMs through it, and the Networks step pings over it.
Leave the field empty when every lab on this vCenter has a gateway your machine can reach.
The SSH access step then checks the key pair only, and the Networks step skips the ping.
Both warn that only labs with a gateway can run.
vCenter itself needs no SSH.

`olab prepare --provider vmware` reads the saved config, so it runs after Save.
Until it has run, the Placement step warns that the folder does not exist yet and the Template step warns that the template is not deployed yet.
After Save, the page prints the `export` line for the password, `olab prepare --provider vmware` and a first `olab up`.
Check template then looks for the template and saves its name in the config.

## Save

Save writes `~/.config/olab/config.yml`.
When the file exists, Save shows the diff first and keeps the old file next to it as `config.yml.<timestamp>`.
The wizard rewrites the file, so comments in it are lost.
Save keeps the file's `default_provider`, so editing another hypervisor does not change what a plain `olab up` targets.

## Rehearse

Rehearse runs `tofu plan` for one VM against the host.
It creates nothing and takes tens of seconds.

## What the wrapper mounts

For `web` only, the wrapper mounts `~/.config/olab` writable and `~/.ssh` read-only.
The page needs them to write the config and to run its SSH checks with your key.
Every other command gets the config read-only.
