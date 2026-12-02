# olab: a lab tool split out of opennms-benchmark

Status: draft for review, 2026-10-20.
Owner: Ronny Trommer.

## Intent

`opennms-benchmark` mixes two kinds of work in one repository.
Lab infrastructure (providers, component roles, deployment specs) changes slowly and should be reusable.
Experiments (plans, runners, results) churn constantly.
A large share of its commits touch only experiments or campaigns, and `experiments/` is far larger on disk than the lab code.

The mix causes two problems.
Experiment churn buries infrastructure work.
A result cannot be traced back to the exact lab code that produced it, because experiments bend shared lab code on their own branches.
A recent benchmark shows both: it added `pg_stat_statements` to a shared role, a Prometheus job, and an `extra_hosts` hook in the Terraform inventory module, all uncommitted on an experiment branch.

olab is a separate, versioned lab tool.
You describe a deployment (which components, how many, what size, on which networks), and olab brings it up and reports where everything is.
It serves benchmarks, customer repros, demos and spikes equally.
Colleagues at OpenNMS and people in the community must be able to use it without knowing its internals.

## Goals

- One command brings up a described deployment on a Proxmox host or a KVM (libvirt) host, and one command tears it down.
- The first reference lab works end to end on both providers: PostgreSQL 18, OpenNMS Horizon Core 36.0.5, one nl6 instance.
- A colleague can do that from the quickstart for their hypervisor alone.
- olab is released as tagged versions, each with a container image that carries the whole toolchain.
- An experiment, repro or demo pins an olab release, so every result traces back to the lab code that built it.
- olab components come from Ansible collections that olab consumes like any other user would: `ansible-opennms` for OpenNMS and its backing services, and a new nl6 collection for nl6.

## Non-goals (for now)

- AWS and Azure providers. They come later. The azure and vmware roots in `opennms-benchmark` do not read topology specs and stay behind.
- Moving experiments. That is a separate project (see "Related projects").
- Single-VM or laptop-only layouts.
- Running workloads. olab stops at "the lab is up and reachable." Creating an nl6 fleet, importing a requisition or driving load belongs to whoever uses the lab.

## Anti-goals

These would make olab a failure even if it technically works.

- olab contains anything specific to one experiment, customer or campaign. If a change is only needed by one user of the lab, it goes in that user's spec or overlay, not in olab.
- The repository contains lab identifiers: hostnames, domains, addresses or VLAN ids of the author's own lab, tokens, vault files or keys. Such identifiers have blocked publishing a lab repository before.
- A user must install Terraform/OpenTofu, a specific Python, or Ansible collections by hand to run a lab.
- olab forks or vendors copies of the `ansible-opennms` roles instead of consuming the collection.

## Constraints

- Repository: `https://code.no42.org/no42/olab`, private at first, public once it is clean of lab identifiers. The repository does not exist yet.
- License: Apache-2.0, matching `opennms-benchmark`, nl6 and `ansible-opennms`.
- Providers in scope: Proxmox (bpg/proxmox) and KVM (dmacvicar/libvirt). Both already read topology specs in `opennms-benchmark` and are the starting point.
- OpenNMS components come from `opennms-forge/ansible-opennms` (today pinned at v0.11.0, `8d94a8b5`). Missing features are added there, not worked around in olab.
- The nl6 role lives in the nl6 project (`labmonkeys-space/nl6`) as its own collection and releases with nl6.
- CI calls Makefile targets only. Actions are pinned to SHAs with the full version in a comment.

## Decided design

### Repository roles

| Thing | Lives in |
|---|---|
| Providers, deployment spec format, CLI, container image, reference catalog | olab |
| OpenNMS Core, Minion, Sentinel, PostgreSQL, Kafka, Elasticsearch, VictoriaMetrics roles | `ansible-opennms` collection |
| nl6 role | nl6 project, as its own collection |
| Experiment specs, runners, overlays, results | `opennms-benchmark`, which becomes the experiments repo |
| Repro, demo and spike specs | wherever that work lives |
| Per-user provider config and secrets | the user's machine, outside every repo |

### Deployments

A deployment spec names components, counts, sizes and networks.
The current `deployments/<slug>/topology.yml` schema (`name`, `description`, `roles.<role>.{count,size,subnets,groups,routes,addresses,disk_gb}`) is the starting point.

olab ships a small catalog of reference deployments anyone can bring up.
The first lab is one of them.
Everyone else carries their own spec next to their own code and hands it to olab.
olab never needs to know who is asking.
A spec that exists for one experiment, such as today's `pg-remotewrite`, lives with that experiment.

Each component in a spec carries its `version` (for example Horizon `36.0.5`, PostgreSQL `18`).
The version is part of what a result traces back to, so it belongs in the spec, not in hidden defaults.
`ansible-opennms` v0.11.0 defaults Core to 36.0.4, so the first lab overrides it.
(Builder's call.)

### Customizing a lab

A user customizes a lab only through three hooks in their own spec.
olab code never changes for one user.

1. **Per-component `vars`.** Passed to the collection role for that component. Example: enabling `pg_stat_statements` on PostgreSQL.
2. **Post-deploy playbooks.** Playbooks owned by the user, listed in the spec, that olab runs after its own deployment against the same inventory. Example: an extra Prometheus scrape job.
3. **`external` hosts.** Hosts that olab adds to the inventory and the endpoints file but does not create or destroy. Example: reusing an existing load generator VM.

If a role cannot do something through its vars, the fix goes into `ansible-opennms` or the nl6 collection, not into olab.

These three hooks are part of the olab interface, together with the endpoints file and the inventory group names.

### Reaching the VMs

The hypervisor host is the SSH jump host.
It is named in the user's config (for example `root@pve.example.net`), and olab reaches every VM through it with an explicit `ProxyCommand` (`ssh -W %h:%p`) in the SSH arguments.
This works the same on Proxmox and KVM and needs no bastion VM in the spec.
The first lab therefore needs no monitoring host to be reachable.
A lab with a gateway is reached through the gateway instead, see below.

### Gateway and isolated mgmt network

Decided for 0.7.0 (#149, #150).
In 0.6.0 the `monitoring` kind had three jobs: observability, SSH jump host, and HTTPS entry on an outside network.
That made the monitor multi-homed on the shared mgmt network and the outside network.
A controller on the mgmt subnet reached the monitor's outside address through the router, and the monitor answered directly over mgmt.
The router's stateful firewall saw one direction only and dropped idle connections, so Ansible sessions stalled and `olab up` failed.

The jobs are split:

- A `gateway` kind is the lab's only way in and out: outside NIC, NAT router and default gateway, DNS forwarder, SSH jump host, outside firewall and HTTPS entry (Traefik).
- The `monitoring` kind is observability only, with no outside NIC.
- A spec with a gateway gets its own isolated mgmt network, carved from `internal.cidr` like `db` and `msgbus`, with its own VLAN.
  Nothing outside the lab sits on it, so every path into the lab is symmetric by construction.
- A spec without a gateway keeps the provider's routed mgmt network and the provider's jump host, as before.
  On vSphere the jump host is optional. A provider without one runs only specs with a gateway and without external hosts.
- No VM other than the gateway may sit on both an isolated network and a routed one, because that would bring the asymmetric path back.

Rejected for egress: an HTTP proxy (every role and tool would have to honour it), NAT on the hypervisor (different per provider, none on vSphere), a second uplink NIC per VM (multi-homing again), and no internet at all (pre-baked images per version).
Inbound forwarding from outside into the lab is out of scope, because external hosts send no traps, flows or syslog into a lab.
The gateway's Traefik routes OpenNMS and nl6 itself, and forwards the observability paths to the monitor's Traefik when the lab has one.

### Preparing a hypervisor

`olab prepare` is a one-time command per hypervisor host.

- **KVM:** creates the libvirt networks olab needs and fetches a pinned Ubuntu 26.04 LTS cloud image (dated release path and SHA256, not a `current` alias).
- **Proxmox:** builds the VM template from the same pinned image. It uses bridges and storage named in the user's config and does not change host networking, because a remote network change can cut off access to the host.

`opennms-benchmark` already has `bootstrap/proxmox-hypervisor-playbook.yml` and template notes (i440fx machine type keeps `ens18`-style NIC names) to start from.

### Wiring

olab wires components together, not only VMs.
For the first lab that means:

- Core connects to PostgreSQL 18.
- Core has a route into nl6's simulated device range through the sim network, so nl6 devices answer SNMP from Core.
- nl6 is installed from its native package by the `labmonkeys.nl6` role.
- The VM needs a `FORWARD` policy of `ACCEPT`, so olab leaves it that way.
- The `nl6_sim_network` name is an olab-side knob for Core's route and the endpoints file. The role does not read it.

### Endpoints

After `up`, olab writes an endpoints file that tells the caller where everything is: hosts, addresses, ports, the nl6 API and sim network, and the Core web UI.
This file and the inventory group names are the whole contract between olab and its users.
Today's `lab-endpoints.<provider>.json` is the starting point.

### Observability

Observability (Prometheus, Grafana, Pyroscope and friends) is a component you add to a spec.
It is not part of every lab, and the first lab does not include it.

### Distribution and pinning

- olab is released as tagged versions (`v0.1.0` and on).
- Each release has a container image bundling OpenTofu, Ansible and the pinned collections (`ansible-opennms`, the nl6 collection).
- Users need only Docker plus their own provider config.
- A user of olab pins a release in one file next to its spec and runs `olab up -f <spec>`.
- Results record that release.

### Per-user config

Provider endpoint, API token, jump host, storage pool, bridges, VLANs, SSH keys and vault material live outside both repositories, under the user's config directory (for example `~/.config/olab/`), and are passed into the container.

### One check module, three callers

Decided for the config wizard (2026-11-08).
`olab/checks.py` holds the checks of a Proxmox, KVM or vSphere host against the config.
Each check names the config key it covers and returns pass, warning or failure with a one-line message that says what to fix.
It runs with the same secret and SSH arguments the real run uses.
Three callers share it:

- The wizard page of `olab web` runs the checks of one step.
- `olab check` runs all of them, prints one line each and exits 1 on a failure. A warning never fails it.
- `olab up` runs the gate set before OpenTofu and stops with the failing check's message and key.

The gate runs on every `olab up`.
No "last good" state is kept, because the host can change under an unchanged config.
On Proxmox it holds only the deterministic checks: API reachable, token privileges, SSH to the jump host and the node, node and storage, snippets enabled, bridges, and the template VM.
The free-address sweep and the VM id listing are left out, because a second lab on the same host owns addresses and ids in the range on purpose.
The tofu rehearsal is left out because it is slow.

KVM has no API, so its checks run `virsh` and `ip -j` on the host over SSH to the jump host.
virsh connects to `qemu:///session` when the provider `uri` path ends with `/session`, else to `qemu:///system`.
The KVM gate holds: SSH to the jump host, `virsh version`, `/dev/kvm`, a storage pool that exists, is a dir, fs or netfs pool with a path and is active, the mgmt bridge or active libvirt network, the outside bridge or active network when set, and the base image volume in the pool.
It runs group by group and stops at the first group that fails.
`/dev/kvm` fails both the wizard and the gate, because the provider defines `kvm` domains with a host-passthrough CPU, which libvirt refuses without acceleration.
Activity comes from the active-only `virsh pool-list --name` and `virsh net-list --name`.
`virsh pool-info` prints its keys in the host's language, so it only adds the free space and the autostart warning when it can be read.
The gate tests a bridge with `test -d /sys/class/net/<name>/bridge` and lists none, so it needs no iproute2.
The wizard lists bridges with `ip -j` only when a bridge is configured.
`olab prepare --provider kvm` creates a missing mgmt libvirt network and downloads the base image, and it reads the saved config.
The wizard runs before that, so in the wizard a missing mgmt network and a missing base image are warnings.
In the gate they fail and name `olab prepare --provider kvm`.

vSphere was added on 2026-11-09.
Its checks read the vCenter inventory through `olab/vsphere_host.py`, the only module that imports pyvmomi.
It hands the checks plain names and sets, and tests replace it with a fake inventory built from dicts.
The host step reads the unauthenticated `/sdk/vimServiceVersions.xml`.
The password step logs in and compares the user's privileges on the root folder with `REQUIRED_PRIVILEGES`, the set the vsphere provider and `ansible/prepare-vmware.yml` need.
The vSphere gate holds: SSH to the jump host, or the private key when no jump host is set, the API answers, login, datacenter, cluster and datastore, the ESXi host in the cluster when `host` is set, the distributed switch, the mgmt port group, the outside port group when set, the VM folder, and the template.
One login serves every inventory group, and it stops at the first group that fails.
`olab prepare --provider vmware` creates the folder and the template, so in the wizard a missing folder and a missing template are warnings.
In the gate they fail and name `olab prepare --provider vmware`.
A VM of the template's name that is not marked as a template fails both.
The distributed switch's uplinks trunking the internal VLAN range is not checked, because vCenter does not see the physical switch.

The secret stays in the environment: the Proxmox token in `api_token_env`, the vSphere password in `password_env`.
The config names the variable, never the value.
The wizard holds one secret in process memory for the session and never writes, logs or returns it.
That secret is bound to a provider and a server: the Proxmox `endpoint` or the vSphere `server`.
It is released only to a request for the same provider and server, so a changed address in the page cannot send it elsewhere.
At start, `olab web` reads the variable of the config's default provider and binds it to the server that config names.
When that variable is unset, it tries the other configured providers, Proxmox first.
A pasted secret replaces it with its own binding.
Every secret variable name seen is stripped from the environment of each subprocess, and tofu gets the secret only for Rehearse.
The save step prints the `export` line with a placeholder.

The wrapper changes its mounts for `web` only: the config directory is writable so the wizard can save, `~/.ssh` is read-only so the SSH checks use the caller's key, and `PROXMOX_VE_API_TOKEN` and `VSPHERE_PASSWORD` are forwarded.
Every other command keeps the read-only config mount.
The wizard rewrites the config through PyYAML, so comments are lost; the diff before Save shows that, and the old file is kept as a timestamped backup.

### CI, releases and testing

Builder's calls, not discussed in detail with the author:

- While the repository is private, CI runs on Forgejo Actions at code.no42.org and images go to the Forgejo container registry there. When the repository goes public, images move to ghcr.
- CI calls Makefile targets only: lint, `tofu validate` and `tofu plan` for both providers, and the image build.
- CI cannot reach real hypervisors. The end-to-end check (first lab up and down on Proxmox and on KVM) is a manual checklist run before each release, with the result noted in the release notes.

### Migration from opennms-benchmark

Copy, then delete.

- olab starts with fresh history. Code is copied from `opennms-benchmark`, not extracted with its history, so no history has to be scrubbed of lab identifiers before going public.
- `opennms-benchmark` stays runnable unchanged while olab grows.
- Once its experiments run against a pinned olab release, `opennms-benchmark` drops its lab parts and becomes the experiments repository.

## Related projects

These ship separately, in this order.

1. **nl6 Ansible collection** in the nl6 project. It moves `bootstrap/roles/nl6` there and keeps what was learned:
   - nl6 keeps devices in memory only, so a unit or image change restarts it and wipes the fleet.
   - Since v0.29.0 it hands out all 256 addresses per /24, which shifts addresses against requisitions built on the old layout.
   - It needs host networking and the privileges for TUN and sysctl.
   olab's first lab depends on this collection.
   olab consumes it by git tag, the same way it consumes `ansible-opennms` (builder's call).
2. **olab**, this document.
3. **Experiments repo.** `opennms-benchmark` drops its lab parts once olab covers them and becomes the experiments repository. Experiments then pin an olab release and carry their own specs and overlays.

## Left to the builder

- The CLI's implementation language and internal structure, as long as it runs inside the container image and the user docs in `website/docs/` stay the only thing a user needs.
- How per-user config is laid out and mounted into the container.
- Whether `up` and `down` use one state directory per deployment or one per provider, as long as two deployments can coexist on one host.
- The exact endpoints file schema, starting from today's `lab-endpoints.<provider>.json`.
- Which existing repo-local roles (`bootstrap/roles`, `deployments/roles`) move to olab, move to `ansible-opennms`, or stay with experiments, applying the anti-goals above.
