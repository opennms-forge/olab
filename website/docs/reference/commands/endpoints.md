---
sidebar_position: 8
---

# olab endpoints

`olab endpoints` prints a deployment's endpoints file.

## Synopsis

```
olab endpoints <name> [--format json|yaml]
```

## Options

| Option | Required | Default | Meaning |
|---|---|---|---|
| `name` | yes | | The deployment, as [`olab show`](show.md) lists it. |
| `--format` | no | `json` | The output format: `json` or `yaml`. |

## What it does

It prints the file `olab up` wrote.
olab keeps it at `~/.local/share/olab/deployments/<name>/endpoints.json`.
A `post_deploy` playbook gets the path of that file as `olab_endpoints_file`.

## The endpoints file

The file names the olab version that wrote it, the deployment, the provider and the jump host.
`measurement` says whether the lab was brought up as a [measurement](../lab-specs/index.md#measurement-labs), and on vSphere `measurement_host` names the ESXi host it is pinned to.
A benchmark report cites those two: they are what the lab asked for and what it got.
Under `components` it lists every component with its kind, its version and its ports.
Each component lists its hosts, and each host has its name, its mgmt address and its address on every lab network it is on.
Under `external` it lists the external hosts of the spec with their address, user and groups.

In a gateway lab the file has `jump_host: olab@<outside>` and an `outside` key on the gateway host.

One component carries the `urls` of the lab's web apps:

- In a gateway lab the `urls` map sits on the gateway component, and every URL is on the gateway's outside address.
- In a routed lab with a monitor, the `urls` map sits on the monitor component, with URLs on its mgmt address.
- In a lab with neither, the `urls` map sits on the first `opennms-core` component and holds only `opennms`, as `https://<mgmt>:8443/opennms/`.
  An `nl6` component in such a lab has its own `urls` map with `nl6`, as plain `http://<mgmt>:8080/`.

`urls` has `grafana`, `prometheus` and `pyroscope` when the lab has a monitor, and `opennms`, `nl6`, `kafka` and `pgadmin` when the lab has them.
`logins` sits on the monitor in both cases and gives the Grafana user `admin` and, when the lab has PostgreSQL, the pgAdmin user `admin@olab.lab`.
Their passwords `grafana_admin_password` and `pgadmin_admin_password` are in `secrets.json`.
Prometheus, Pyroscope and Kafbat have no login.
Prometheus has its remote-write receiver on, and Kafbat is read-write.
OpenNMS uses `admin`/`admin`.
In a lab with a gateway or a monitor, every web tool is behind Traefik with a self-signed certificate.

In a Compose lab, each component with a web app has its own `urls` map, with a plain `http://127.0.0.1:<port>/` URL at its published port.
The `grafana` and `pgadmin` components carry their own `logins`.

## Reach a VM over SSH

The VMs sit behind the hypervisor, so reach them through the `jump_host` from the config.
For example `ssh -i ~/.ssh/id_ed25519 -J root@pve.example.net olab@192.0.2.101`.
The user on every VM is `olab`.
The `-i` names `ssh_private_key` from the config.
The VMs trust that key only, so without it ssh offers your default identities and the VM answers `Permission denied (publickey)`.
In a lab with a gateway, the jump host is the gateway at its outside address.

## Exit codes

It exits 2 when no deployment has that name, or when the deployment has no endpoints file yet.

## Examples

```sh
olab endpoints core-single
olab endpoints core-single --format yaml
```

## See also

- [`olab show`](show.md) prints the same data as a short summary.
