---
sidebar_position: 1
sidebar_label: Overview
---

# Lab specs

A spec is a YAML file that describes one lab.
[`olab validate`](../commands/validate.md) checks it without touching a hypervisor.
Errors name the location in the spec, for example `components.core.routes[0].via`.

This is `core-single` from the catalog, a whole spec:

```yaml
olab: 2
name: core-single
description: PostgreSQL 18, Horizon Core 36.0.6 and nl6.
components:
  database: {kind: postgresql, version: "18", resources: {cpu: 2, memory: 4Gi}, networks: [db]}
  core:
    kind: opennms-core
    version: "36.0.6"
    resources:
      cpu: 4
      memory: 16Gi
    networks: [db, sim]
    routes: [{via: nl6}]
  nl6: {kind: nl6, version: "0.41.0", resources: {cpu: 2, memory: 4Gi}, networks: [sim]}
external: {}
post_deploy: []
```

## Top level

| Field | Required | Type | Meaning |
| --- | --- | --- | --- |
| `olab` | yes | integer | Spec format version. Must be `2`. |
| `name` | yes | string | Deployment name. Matches `^[a-z][a-z0-9-]{0,19}$`. Prefixes every VM name and names the state directory. |
| `description` | no | string | Free text. Default empty. |
| `measurement` | no | boolean | The lab is a measurement: the hypervisor must not move it or reclaim from it while it runs. Default `false`. See [Measurement labs](#measurement-labs). |
| `components` | yes | mapping | Instance name to component. At least one entry. |
| `external` | no | mapping | Host name to external host. Default empty. |
| `post_deploy` | no | list of strings | Playbooks to run after the deployment. Default empty. |

Unknown keys are an error at every level, except inside `vars`.

## Measurement labs

A benchmark is only worth what its conditions are worth.
On a vSphere cluster with DRS, a VM can be migrated to another host in the middle of a run.
The migration traces the guest's memory for as long as it lasts and stalls the VM at the switchover, the new host may have a different CPU, and other VMs moved onto the old host change the numbers without touching the lab at all.
None of that appears in the results.

`measurement: true` tells olab the lab must be held still.
What that means is the provider's business:

| Provider | What a measurement lab gets |
| --- | --- |
| vmware | DRS may not move the VMs, and their memory is reserved in full. Needs `providers.vmware.host`. |
| proxmox | The NUMA placement of `providers.proxmox.numa`, which must be configured. |
| kvm | The NUMA placement of `providers.kvm.numa`, which must be configured. |

### What "held still" covers

The mark stops the hypervisor's own scheduling, and nothing else.

On vmware, DRS may still recommend a migration, and vCenter shows the recommendation; it may not perform one.
A person can still vMotion the lab by hand, vSphere HA still restarts its VMs after a host failure, and putting the host in maintenance mode still evacuates it.
Other tenants' VMs may still be placed on the host and compete for its CPU, which is why the lab names the host it runs on: you pick a host you are willing to share.
CPU is not reserved: vSphere denominates a CPU reservation in MHz, and a value guessed from the host's clock either fails admission control or reserves too little to matter.

On proxmox and kvm the mark asserts the existing NUMA placement is configured, so a VM's CPUs and memory stay on one socket between trials.
It adds nothing beyond that.

olab never brings up a measurement lab it cannot hold still.
When the hypervisor refuses, or the configuration it needs is missing, `olab up` stops and says what is missing, before it creates anything.
On vmware that includes a lab whose VMs add up to more memory than the host is built with, because the reservation could never be admitted.
olab cannot see what other VMs have already reserved on that host, so a reservation can still be refused when the VMs are created.
[`olab check -f <spec>`](../commands/check.md) answers the same question without creating anything either.

Once a measurement lab has state, `olab up` refuses a second run, because that run would re-apply the configuration underneath whatever is being measured.
That holds whether the lab came up or the first run failed part way, and it holds for a lab that gained the mark after it came up.
Run [`olab down`](../commands/down.md) first.

## The parts

- [Components](components.md): the VMs of the lab, their kinds, their resources and how olab wires them.
- [Networks and routes](networks.md): the lab networks a component joins and its static routes.
- [Gateway](gateway.md): the fields of a `gateway` component.
- [Monitoring](monitoring.md): the fields of a `monitoring` component.
- [External hosts](external-hosts.md): hosts olab configures and does not create.
- [Post-deploy playbooks](post-deploy.md): your own playbooks, run after the deployment.
