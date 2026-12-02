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
olab: 1
name: core-single
description: PostgreSQL 18, Horizon Core 36.0.6 and nl6.
components:
  database: {kind: postgresql, version: "18", size: c2-m4, networks: [db]}
  core:
    kind: opennms-core
    version: "36.0.6"
    size: c4-m16
    networks: [db, sim]
    routes: [{via: nl6}]
  nl6: {kind: nl6, version: "0.40.2", size: c2-m4, networks: [sim]}
external: {}
post_deploy: []
```

## Top level

| Field | Required | Type | Meaning |
| --- | --- | --- | --- |
| `olab` | yes | integer | Spec format version. Must be `1`. |
| `name` | yes | string | Deployment name. Matches `^[a-z][a-z0-9-]{0,19}$`. Prefixes every VM name and names the state directory. |
| `description` | no | string | Free text. Default empty. |
| `components` | yes | mapping | Instance name to component. At least one entry. |
| `external` | no | mapping | Host name to external host. Default empty. |
| `post_deploy` | no | list of strings | Playbooks to run after the deployment. Default empty. |

Unknown keys are an error at every level, except inside `vars`.

## The parts

- [Components](components.md): the VMs of the lab, their kinds, their sizes and how olab wires them.
- [Networks and routes](networks.md): the lab networks a component joins and its static routes.
- [Gateway](gateway.md): the fields of a `gateway` component.
- [Monitoring](monitoring.md): the fields of a `monitoring` component.
- [External hosts](external-hosts.md): hosts olab configures and does not create.
- [Post-deploy playbooks](post-deploy.md): your own playbooks, run after the deployment.
