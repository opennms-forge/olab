---
sidebar_position: 6
---

# olab down

`olab down` destroys a deployment and frees its addresses.

## Synopsis

```
olab down <name>
```

## Options

| Option | Required | Default | Meaning |
|---|---|---|---|
| `name` | yes | | The deployment to destroy, as [`olab show`](show.md) lists it. |

## What it does

It destroys the VMs with OpenTofu, removes the deployment's directory and frees its addresses, lab networks and VM ids.
It removes the lab's host keys from olab's `known_hosts`, so a later lab on the same addresses connects without a host key warning.
It does not ask for confirmation.

A Compose lab has no VMs and no host keys.
There it runs `docker compose down -v --remove-orphans`, which removes the containers, networks and volumes, then removes the deployment's directory and frees its lab networks and host ports.

It also works on a deployment whose `up` failed halfway.
It reads the provider from the deployment, so it takes no `--provider`.

## Exit codes

It exits 1 when OpenTofu cannot destroy the VMs.
The deployment is kept then, with its addresses still reserved:

```
olab: error: ...; deployment core-single is kept, fix the cause and re-run `olab down core-single`
```

It exits 2 when no deployment has that name.
It also exits 2 when the config cannot be loaded and the deployment still has VMs to destroy.

## Examples

```sh
olab down core-single
```

## See also

- [`olab show`](show.md) lists the deployments.
