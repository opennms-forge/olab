---
sidebar_position: 1
sidebar_label: Overview
---

# Commands

`olab` has one subcommand per task.

| Command | What it does |
|---|---|
| [`olab validate`](validate.md) | check a spec file |
| [`olab up`](up.md) | create or update a deployment |
| [`olab check`](check.md) | check the provider config against the host |
| [`olab prepare`](prepare.md) | ready a hypervisor once: base image, template, mgmt |
| [`olab down`](down.md) | destroy a deployment and free its addresses |
| [`olab show`](show.md) | list deployments, or show one |
| [`olab endpoints`](endpoints.md) | print a deployment's endpoints file |
| [`olab web`](web.md) | serve the setup wizard, a page that draws a deployment, and the stack editor |

`olab --version` prints the version and `olab <command> --help` prints the options of one command.

```sh
olab --version
```

## Exit codes

Every command uses the same three codes.

| Code | Meaning |
|---|---|
| `0` | The command did what it was asked. |
| `1` | A step against the host failed: OpenTofu, Ansible or SSH. `olab check` also exits 1 when a check fails. |
| `2` | olab did not start the work: the spec or the config is wrong, a deployment does not exist, addresses ran out, or the command line is wrong. |

On 1 and 2, olab prints one line that starts with `olab: error:` on standard error.
`olab check` is one exception: it exits 1 after its check lines, with no error line.
A wrong command line is the other: olab prints the usage and a line such as `olab up: error: the following arguments are required: -f/--file`.
A config error names the key to fix, and a spec error names the file and the field.

## Files

| Path | What it holds |
|---|---|
| `~/.config/olab/config.yml` | The provider config. The [config reference](../configuration/config-file.md) lists its keys. |
| `~/.local/share/olab/` | The state: the address allocations and one directory per deployment. |
| `~/.local/share/olab/deployments/<name>/` | One deployment: its allocation, its OpenTofu state, its secrets and its endpoints file. |
| `/opt/olab/catalog/` | The catalog specs inside the image. |

The wrapper mounts the current directory into the container at `/work`, so a spec is named by a path below the directory you run `olab` from.
Run olab from the directory that holds your spec files, and keep post-deploy playbooks below it.

## Environment

| Name | Read by | Meaning |
|---|---|---|
| `OLAB_VERSION` | wrapper | The image tag to run, see [Pin the olab version](../../operations/pin-the-version.md). |
| `.olab-version` | wrapper | A file in the current directory that names the image tag. `OLAB_VERSION` wins over it. |
| `OLAB_WEB_BIND` | `olab web` | The address `olab web` listens on. The wrapper sets it itself, see [`olab web`](web.md). |
| `OLAB_CONFIG`, `OLAB_STATE_DIR` | olab | The config file and the state directory. The wrapper always sets both to the paths above and ignores values from your shell. |

The wrapper also passes every variable that the config names in `api_token_env` or `password_env` into the container.
