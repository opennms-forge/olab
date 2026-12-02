---
sidebar_position: 2
---

# olab validate

`olab validate` checks a spec file and creates nothing.

## Synopsis

```
olab validate -f <spec>
```

## Options

| Option | Required | Default | Meaning |
|---|---|---|---|
| `-f`, `--file` | yes | | The spec file to check. |

## What it does

It loads the [spec](../lab-specs/index.md) the way `olab up` does and prints the lab name and its number of VMs, such as `core-single: 3 nodes`.
It reads no config and contacts no host, so it works before a hypervisor is set up.
It does not check that the `post_deploy` playbooks exist.
`olab up` does that.

## Exit codes

It exits 2 when the spec is wrong, with the file and the field in the message:

```
olab: error: lab.yml: components.core.size: 'big' does not match '^c[0-9]+-m[0-9]+(-d[0-9]+)?$'
```

## Examples

```sh
olab validate -f /opt/olab/catalog/core-single.yml
olab validate -f lab.yml
```

## See also

- [`olab up`](up.md) deploys the spec.
