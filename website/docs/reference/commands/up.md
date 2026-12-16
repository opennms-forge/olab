---
sidebar_position: 3
---

# olab up

`olab up` creates the deployment a spec describes, or updates it when it already exists.

## Synopsis

```
olab up -f <spec> [--provider <name>]
```

## Options

| Option | Required | Default | Meaning |
|---|---|---|---|
| `-f`, `--file` | yes | | The [spec file](../lab-specs/index.md) to deploy. |
| `--provider` | no | `default_provider` from the config | The provider to deploy on: `proxmox`, `kvm`, `vmware` or `compose`. |

## What it does

1. It loads the spec and the config and checks that every `post_deploy` playbook exists.
2. It runs the gate, the checks of [`olab check`](check.md) that cannot give a false alarm. A failure stops it before anything is created.
3. It reserves the mgmt addresses, the lab networks and the VM ids, and creates the deployment's secrets.
4. It creates the VMs with OpenTofu. In a lab with a gateway, the gateway comes first and olab waits until it answers.
5. It writes the Ansible inventory and the endpoints file, and waits until every VM answers SSH.
6. It configures the VMs with Ansible, then runs the `post_deploy` playbooks in the order the spec lists them.
7. It prints the summary: one line per VM with its address and ports, and the URLs of the lab's web apps.

The deployment is named after `name` in the spec.
Running `olab up` again applies the spec again, so a changed version or changed `vars` update the lab in place.
Changing the components, their `count` or their networks needs `olab down` first.

### Compose

On the `compose` provider there is no OpenTofu, no SSH and no Ansible.
`olab up` refuses a spec that needs them, as the [Compose quickstart](../../quickstart/compose.md#what-a-compose-lab-refuses) lists.
It runs the gate, then reserves the lab networks and a block of host ports, and creates the deployment's secrets.
It renders the lab as a Compose project into the deployment's `compose/` directory.
Then it runs `docker compose up --wait`, which returns once every container is healthy and every route to nl6 is set.
It prints the summary with `http://127.0.0.1:<port>` URLs.

A changed version is not always applied in place on the `compose` provider.
The Core keeps its etc directory in a volume, so a new Core version would start with the old version's configuration.
PostgreSQL refuses a data volume of an older major version.
Run `olab down` before you change the Core's version or PostgreSQL's major version.

A spec with a [gateway](../lab-specs/gateway.md) needs an `outside` network in the [provider config](../configuration/config-file.md).
A lab on Proxmox VE needs `template_vm_id` in the config and a lab on vSphere needs `template`.
[`olab prepare`](prepare.md) creates both.

## Exit codes

It exits 2 when the spec, the config or the gate stops it.
Nothing was created then.

It exits 1 when OpenTofu, Ansible or SSH fails.
Once the work has started, the deployment is partially created and the message says so:

```
olab: error: ...; deployment core-single is partially created; re-run `olab up` or run `olab down core-single`
```

Fix the cause and run `olab up` again, or remove the lab with [`olab down`](down.md).

## Measurement labs

A lab with [`measurement: true`](../lab-specs/index.md#measurement-labs) is brought up only when the hypervisor can hold it still, and once it has state it refuses a second `olab up`:

```
olab: error: deployment bench is a measurement and has state from an earlier `olab up`; run `olab down bench` first
```

A second run would re-apply the configuration underneath whatever is being measured.
That also applies after a partial failure, so the message there names `olab down` alone.

## Examples

```sh
olab up -f /opt/olab/catalog/core-single.yml
olab up -f lab.yml --provider kvm
```

## See also

- [`olab check`](check.md) describes the gate.
- [`olab endpoints`](endpoints.md) prints what `up` recorded.
- [`olab web`](web.md) draws the lab.
