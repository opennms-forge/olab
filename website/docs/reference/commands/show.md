---
sidebar_position: 7
---

# olab show

`olab show` lists the deployments, or prints the summary of one.

## Synopsis

```
olab show [<name>]
```

## Options

| Option | Required | Default | Meaning |
|---|---|---|---|
| `name` | no | all deployments | The deployment to show. |

## What it does

Without a name it prints one line per deployment: its name, its provider, its number of VMs and their mgmt addresses.
It prints nothing when there is no deployment.

With a name it prints the summary `olab up` printed at the end: one line per VM with its address and ports, and the URLs of the lab's web apps.
A lab brought up as a [measurement](../lab-specs/index.md#measurement-labs) gets one more line, `measurement: held still`, with the ESXi host it is pinned to on vSphere.
A gateway is listed with its outside address.

It reads what olab recorded at `olab up` and does not ask the hypervisor.
A VM that was stopped or deleted by hand still shows.

## Exit codes

It exits 2 when no deployment has that name, or when the deployment has no endpoints file yet because its `up` did not get that far.

## Examples

```sh
olab show
olab show core-single
```

## See also

- [`olab endpoints`](endpoints.md) prints the same data for a program to read.
- [`olab web`](web.md) draws it.
