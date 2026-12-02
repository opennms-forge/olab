---
sidebar_position: 2
---

# Upgrade notes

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
