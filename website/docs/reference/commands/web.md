---
sidebar_position: 9
---

# olab web

`olab web` serves local pages: the setup wizard that writes the config, a diagram of a deployment, and an editor that builds a Compose stack.

## Synopsis

```
olab web [<name>] [--port <port>] [--bind <address>]
```

## Options

| Option | Required | Default | Meaning |
|---|---|---|---|
| `name` | no | the first deployment | The deployment the page opens on. |
| `--port` | no | `8480` | The port to listen on. |
| `--bind` | no | `$OLAB_WEB_BIND`, or `127.0.0.1` | The address to listen on. |

## What it does

It prints the URL to open and serves the page until you press Ctrl-C.
It blocks the shell, so run other olab commands in a second one.

The URL names the lab view at `/`, `http://127.0.0.1:8480/` by default, which opens on the first deployment or on the one you name.
The navbar on every page leads to the others:

| Navbar | Page | URL |
|---|---|---|
| Deployments | [The lab view](#the-lab-view) | `/` |
| Editor | [The stack editor](#the-stack-editor) | `/editor` |
| Provider Configuration | [The setup wizard](#the-setup-wizard) | `/setup` |

Without a config, start with Provider Configuration.

### Who can reach the page

The wrapper publishes the port on `127.0.0.1` of your machine only.
It sets `OLAB_WEB_BIND` inside the container itself, so a value from your shell is ignored.
Do not pass `--bind` through the wrapper.
It would bind an address inside the container, and the published port then reaches nothing.
The variable and `--bind` are for olab run outside the container, for example from a source checkout.
Anyone who can reach the port can read the lab's passwords, so bind another address only on a network you trust.

olab web answers only requests addressed to an IP address, `localhost` or the machine's host name, and refuses other names with 403, so a page on another domain cannot read it through DNS rebinding.

### What the wrapper mounts

For `web` only, the wrapper mounts `~/.config/olab` writable and `~/.ssh` read-only.
The page needs them to write the config and to run its SSH checks with your key.
It also passes `PROXMOX_VE_API_TOKEN` and `VSPHERE_PASSWORD` into the container when they are set.
Every other command gets the config read-only.

## The lab view

The page draws a deployment as a wiring diagram.
The management network is a bar on top and each lab network is a colored bar below.
Each VM is a card with its kind, version, vCPU, memory and disk, joined to every network it is on with its address there.
In a gateway lab the mgmt bar is the lab's isolated network, and the gateway has its own ssh line to its outside address.
An outside bar above mgmt joins the gateway at its outside address and is labelled with the provider's `outside` bridge, network or port group.
A dashed box labelled External Access frames the outside bar, and one labelled Isolated Lab frames the VMs and the internal networks, with mgmt inside it in a gateway lab.
Click a card for its ports and a ready-to-copy `ssh -J` command.
External hosts are dashed cards.
A picker switches between deployments.
Provider Configuration in the navbar opens the setup wizard in edit mode, prefilled from the config, on the first step whose check fails.

Below the diagram, an Applications table lists the lab's web apps with their URL and login.
The rows follow the URLs in the [endpoints file](endpoints.md), through the gateway or the monitoring VM.
A lab without either lists OpenNMS over HTTPS on the Core's mgmt address, port 8443, with a self-signed certificate.
Passwords show as dots until you click Show or Copy.
OpenNMS keeps its default `admin` password, and the Grafana and pgAdmin passwords come from the deployment's `secrets.json`.
Open starts the app in a new tab.

The page draws what olab recorded at `olab up`, from the files in the deployment's state directory.
It does not ask the hypervisor, so a VM that was stopped or deleted by hand still shows.
Reload the page after an `up` or `down`.

## The stack editor

The page builds an OpenNMS stack from components you pick, and downloads it as a tar.gz that runs with plain Docker Compose, or as a lab spec for [`olab up`](up.md).
It needs no config and no container engine, and it leaves nothing in olab's state directory.
[Build a stack with the editor](../../build-your-own-lab/stack-editor.md) walks through it.

## The setup wizard

The wizard writes `~/.config/olab/config.yml` for you.
Pick the provider in the Provider dropdown at the top.
It lists the providers in the config first, with the default marked, and then the ones you can add.
Picking another one opens the page for it, after asking when you have unsaved changes.
Each step checks its values against the host and says what to fix when a check fails.
Next stays disabled until the step's check passes.
A warning does not block it.

### Proxmox VE

The steps are Host, API token, SSH access, Node and storage, Networks, VM ids and Summary.

The page needs the API token once.
Paste it in the API token step, or export `PROXMOX_VE_API_TOKEN` before `olab web` and the step skips the paste.
`olab web` keeps the token in memory for the session and never writes it to a file.
The config stores only the name of the variable that holds it.
`olab web` binds the token to the endpoint the config names and sends it nowhere else.

After Save, the page prints the `export` line for the token, `olab prepare` and a first `olab up`.
Run them in the shell you run olab from.
Check template then finds the template VM that `olab prepare` built and saves its id in the config.

### KVM

The steps are Host, SSH access, Pool, Networks, Image and Summary.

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

### vSphere

The steps are Host, Password, SSH access, Placement, Networks, Template and Summary.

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

### Docker Compose

The only step is Summary, where Save adds `compose: {}` to the config.
`olab web` runs without the container engine's socket, so it cannot check the engine.
After Save, the page prints `olab check --provider compose`, which does, and a first `olab up`.

### Summary

Save writes `~/.config/olab/config.yml`.
When the file exists, Save shows the diff first and keeps the old file next to it as `config.yml.<timestamp>`.
When the file already holds the checked values, the step says the config is ready and shows only the next steps.
The wizard rewrites the file, so comments in it are lost.
Save keeps the file's `default_provider`, so editing another hypervisor does not change what a plain `olab up` targets.

### Rehearse

Rehearse runs `tofu plan` for one VM against the host.
It creates nothing and takes tens of seconds.

## Exit codes

It exits 0 when you stop it with Ctrl-C.
It exits 2 when you name a deployment that does not exist.

## Examples

```sh
olab web
olab web core-single
olab web --port 9000
```

## See also

- [`olab prepare`](prepare.md) is the step after the wizard.
- [`olab check`](check.md) runs the wizard's checks from the shell.
