---
sidebar_position: 2
---

# Upgrade notes

## 0.14.0: new catalog names, and Compose labs run Horizon 37

The catalog specs have [new names](../build-your-own-lab/catalog.md#names) that say where a lab can run:

| Before | Now |
| --- | --- |
| `core-single`, `compose-core-single` | `core` |
| `core-minion-kafka`, `compose-minion-kafka` | `minion` |
| `compose-flows` | `flows-sentinel` |
| `core-kafka-monitor` | `vm-minion-monitor` |
| `core-kafka-gateway` | `vm-minion-gw` |
| `core-sentinel-flows` | `vm-flows-sentinel-gw` |

A running lab keeps its old name, and a new spec brings up a second lab next to it.
Bring the old one down by name, for example `olab down core-single`.

`core` and `minion` have the same small sizes on VMs as on Compose.
The Core gets 2 CPUs and 6 GiB, where the VM specs gave it 4 CPUs and 16 GiB.
To keep the old sizes, copy the spec and raise its `resources`.

The specs that run on Compose now use Horizon 37.0.0, like the VM specs.
An upgrade of a Horizon 36 Compose lab in place is not tested.

## 0.13.0: VM labs run Horizon 37

olab 0.13.0 deploys OpenNMS with ansible-opennms v0.19.0, which installs JDK 25.
Horizon 36 starts on JDK 21 only, so the Core, Minion and Sentinel roles refuse a version below 37.0.0 before they install anything.
The VM catalog specs run Horizon 37.0.0.
In your own specs, set every `opennms-core`, `opennms-minion` and `opennms-sentinel` version to `37.0.0` or later.
Compose labs run the OpenNMS images and keep the version their spec names.

A lab that already runs Horizon 36 does not upgrade in place in one run.
Bring it down with `olab down` and up again with `olab up`.

## 0.11.0: `size` becomes `resources`

olab 0.11.0 reads spec format 2 only.
Set `olab: 2` and replace each component's `size` string with a `resources` block in Kubernetes units.

```yaml
# 0.10
olab: 1
components:
  database: {kind: postgresql, version: "18", size: c2-m4-d50, networks: [db]}
  core:
    kind: opennms-core
    version: "36.0.6"
    size: c4-m16

# 0.11
olab: 2
components:
  database: {kind: postgresql, version: "18", resources: {cpu: 2, memory: 4Gi, disk: 50Gi}, networks: [db]}
  core:
    kind: opennms-core
    version: "36.0.6"
    resources:
      cpu: 4
      memory: 16Gi
```

`olab validate -f` on a format 1 spec prints the replacement for every component.
[Resources](../reference/lab-specs/components.md#resources) lists the keys and units.

## 0.7.0: `outside` moves to a gateway

olab 0.7.0 moved `outside` from the `monitoring` component to a `gateway` component.
A spec that keeps `outside` on a monitor fails validation.
Bring a 0.6.0 lab down with 0.6.0 and up again with 0.7.0.

```yaml
# 0.6.0
monitor:
  kind: monitoring
  version: "1"
  size: c2-m4
  networks: [db, msgbus]
  outside: {address: dhcp}

# 0.7.0
monitor:
  kind: monitoring
  version: "1"
  size: c2-m4
  networks: [db, msgbus]
gw: {kind: gateway, version: "1", size: c1-m1, outside: {address: dhcp}}
```

[Add a gateway](../build-your-own-lab/gateway.md) describes the component.

## State owned by root

The container runs as your user, so the files olab writes belong to you.
Earlier releases ran it as `root`.
On a Linux host, take over state those versions wrote once:

```sh
sudo chown -R "$(id -u):$(id -g)" ~/.local/share/olab
```

The wrapper stops with this command in its message when it finds such a file.
