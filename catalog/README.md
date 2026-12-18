# Catalog

Ready-made lab specs.
The olab image carries them under `/opt/olab/catalog/`.

| Spec | What it runs | VMs | Compose | Nodes | CPUs | Memory | VM disk |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [`core`](core.yml) | PostgreSQL, Core | yes | yes | 3 | 4 | 8 GiB | 80 GiB |
| [`core-victoria`](core-victoria.yml) | `core` plus VictoriaMetrics | yes | yes | 4 | 5 | 9 GiB | 130 GiB |
| [`minion`](minion.yml) | `core` plus Kafka and a Minion | yes | yes | 5 | 6 | 14 GiB | 150 GiB |
| [`flows`](flows.yml) | `minion` plus Elasticsearch and VictoriaMetrics, the Core stores the flows | yes | yes | 7 | 8 | 17 GiB | 250 GiB |
| [`flows-sentinel`](flows-sentinel.yml) | `flows` plus a Sentinel, which stores the flows | yes | yes | 8 | 9 | 21 GiB | 270 GiB |
| [`vm-minion-monitor`](vm-minion-monitor.yml) | `minion` plus a monitoring VM | yes | no | 6 | 14 | 36 GiB | 180 GiB |
| [`vm-minion-gw`](vm-minion-gw.yml) | `vm-minion-monitor` plus a gateway | yes | no | 7 | 15 | 37 GiB | 190 GiB |
| [`vm-flows-sentinel-gw`](vm-flows-sentinel-gw.yml) | `flows-sentinel` plus a monitoring VM and a gateway | yes | no | 10 | 25 | 57 GiB | 340 GiB |

- Every lab has nl6, which simulates the devices and the load.
- VMs means Proxmox, KVM or vSphere, the `proxmox`, `kvm` and `vmware` providers.
  Compose means a container engine, the `compose` provider.
- A node is a VM, or a container on Compose.
- CPUs and memory are the sum over all nodes.
  The `vm-*` specs give each node more than the others do.
- On Compose, give the container engine 2 GiB more than the lab's memory.
- VM disk is the sum of the virtual disks.
  Compose sets no disk size.
- The `-gw` specs need an `outside` network in the provider config.

## Names

A name is `[vm-|compose-]<lab>[-<extra>]`, 20 characters at most, and the file name matches the spec's `name`.

- The prefix says where the lab can run.
  `vm-` stands for Proxmox, KVM or vSphere, and `compose-` for Compose only.
  Without a prefix it runs on all of them.
- The lab is `core`, `minion` or `flows`.
- An extra is one thing added to that lab: `victoria`, `sentinel`, `monitor` or `gw`.
  A `-gw` spec has the monitoring VM too.

`tests/test_catalog.py` checks the prefixes and the numbers in the table.

Deployment names are global across providers.
To run the same lab on two providers at once, copy the spec and change its `name`.
