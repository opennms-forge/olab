---
sidebar_position: 4
---

# olab check

`olab check` checks the config against the host without bringing anything up.

## Synopsis

```
olab check [--provider <name>] [-f <spec file>]
```

## Options

| Option | Required | Default | Meaning |
|---|---|---|---|
| `--provider` | no | `default_provider` from the config | The provider to check: `proxmox`, `kvm`, `vmware` or `compose`. |
| `-f`, `--file` | no | none | A lab spec. The checks that lab needs run too, so you learn before `olab up` whether the host can run it. |

## What it does

It prints one line per check: `ok`, `warn` or `FAIL`, then the config key and a message.
A warning, such as an address in the mgmt range that answers ping, does not fail it.

The checks come in two sets.
The gate is the set that cannot give a false alarm.
`olab check` adds a ping sweep of the mgmt range and, on Proxmox VE, a listing of the VM ids in use.
Those two only warn.

Some checks depend on the lab, not only on the config.
A lab with [`measurement: true`](../lab-specs/index.md#measurement-labs) needs the host to hold it still, which an ordinary lab does not.
Pass the spec with `-f` to run those too; without it `olab check` asks only what the config alone can answer.

`olab up` runs the gate every time before it creates anything.
On a failure it stops with an error that names the config key to fix:

```
olab: error: providers.proxmox.node: check failed: node pve not found, the host has pve1
```

### Proxmox VE

The gate checks that the API token works and holds every [privilege olab needs](../configuration/proxmox-privileges.md).
It then checks SSH to the jump host and to the node, the node, the storage and the snippets datastore.
It then checks the bridges and the template VM.
A missing template fails it with a hint to run `olab prepare`.

### KVM

The checks run over SSH to the jump host.
The gate checks that SSH works, that `virsh` answers and that `/dev/kvm` exists.
It then checks that the storage pool exists and is active, and that the mgmt bridge or active libvirt network exists.
It checks the outside bridge or network the same way when one is set, and that the base image is in the pool.
It tests a bridge under `/sys/class/net`, so it needs no iproute2.
A missing mgmt network or base image fails it with a hint to run `olab prepare --provider kvm`.

### vSphere

The gate checks that SSH to the jump host works, or that the private key exists when no jump host is set.
It then checks that the vSphere API answers, that the login works, and that the datacenter, cluster and datastore exist.
It then checks that the ESXi host is in the cluster when `host` is set, and that the distributed switch and the mgmt port group exist.
It checks the outside port group when one is set, the VM folder and the template.
A missing folder or template fails it with a hint to run `olab prepare --provider vmware`.
So does a template that is still a plain VM.
The password comes from the variable named in `password_env`.
When the login fails, `olab check` skips the ping sweep, because a second rejected login brings a vCenter account lockout closer.

### Compose

The gate checks that the container engine answers with Docker Engine API version 1.44 or newer, which is Docker 25.
It then checks that the Docker Compose in the olab image is 2.23.1 or newer.
With `-f`, it first refuses a spec that a Compose lab cannot run, as `olab up` does.
It then checks that the engine has as much memory as the lab's containers add up to.
On an x86_64 engine it then starts the lab's OpenNMS image once to check that the CPU has AVX2 (x86-64-v3).
The first run pulls that image, which can take a few minutes.
An arm64 engine, or a lab without an OpenNMS component, skips this check.
A Compose lab has no mgmt network, so there is no ping sweep.

## Exit codes

It exits 1 when a check fails and 0 when every check passes or only warns.
It exits 2 when the config cannot be loaded, or when `-f` names a spec that does not exist or does not parse.
On the `compose` provider it also exits 2 for a spec that a Compose lab cannot run.

## Examples

```sh
olab check
olab check --provider vmware
olab check --provider vmware -f catalog/vm-flows-sentinel-gw.yml
```

## See also

- [`olab prepare`](prepare.md) creates what a failed template, image or network check asks for.
- [`olab web`](web.md) runs the same checks step by step in the setup wizard.
