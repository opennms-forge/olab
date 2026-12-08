---
sidebar_position: 2
---

# Write a spec

Copy a [catalog](catalog.md) spec next to your experiment and change it.
The [lab spec reference](../reference/lab-specs/index.md) lists every field.
Check your spec with `olab validate` before you bring it up:

```sh
olab validate -f lab.yml
olab up -f lab.yml
```

Catalog specs follow the slug scheme of the [opennms-benchmark deployments](https://github.com/opennms-forge/opennms-benchmark/tree/main/deployments): `<focus>-<shape>`.
The focus is the component that sets the topology apart, such as `vm`, `mimir` or `es`, or `core` when none does.
The shape is `single`, `min`, `ha` or `cluster`.
The file name matches the spec's `name`.

olab offers three hooks, and olab code never changes for one lab.

## Component vars

Component vars are passed to the collection role of that component:

```yaml
components:
  core:
    kind: opennms-core
    version: "36.0.6"
    resources:
      cpu: 4
      memory: 16Gi
    networks: [db, sim]
    vars:
      opennms_jvm_conf: {JAVA_HEAP_SIZE: 8192}
```

Kafka downloads its release from archive.apache.org.
olab retries the download for about six minutes, then fails with the URL.
A re-run is safe, and a broker that already has Kafka downloads nothing.
To use a mirror, set `kafka_url` on the Kafka component:

```yaml
  kafka:
    kind: kafka
    version: "4.4.0"
    resources:
      cpu: 2
      memory: 4Gi
    networks: [msgbus]
    vars:
      kafka_url: https://downloads.apache.org/kafka/4.4.0/kafka_2.13-4.4.0.tgz
```

## Post-deploy playbooks

Post-deploy playbooks are your own playbooks.
olab runs them after its own deployment, against the same inventory.
Inside the container `~` is a container-local directory, so a playbook refers to files on your machine by absolute paths below the spec file's directory.

```yaml
post_deploy:
  - playbooks/prometheus-scrape.yml
```

The [post-deploy reference](../reference/lab-specs/post-deploy.md) says what each playbook is given.

## External hosts

External hosts are machines olab adds to the inventory and the endpoints file but never creates or destroys:

```yaml
external:
  loadgen:
    address: 192.0.2.50
    user: ubuntu
    groups: [loadgen]
    vars: {loadgen_threads: 8}
```

The [external hosts reference](../reference/lab-specs/external-hosts.md) lists the fields and the limits in a lab with a gateway.
