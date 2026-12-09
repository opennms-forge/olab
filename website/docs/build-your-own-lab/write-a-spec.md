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
[Tune a component](#tune-a-component) shows two of them at work.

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

## Tune a component

Tuning needs no new kind.
Where the setting goes depends on whether the component's role has a variable for it.

### A setting the role exposes

Set the role variable in the component's `vars`.
The `opennms_core` role renders `opennms_jvm_conf` into `opennms.conf`, so this Core starts with a fixed 16 GiB heap and touches all of it at start:

```yaml
components:
  core:
    kind: opennms-core
    version: "36.0.6"
    resources:
      cpu: 8
      memory: 32Gi
    networks: [db, sim]
    vars:
      opennms_jvm_conf:
        JAVA_INITIAL_HEAP_SIZE: 16384
        JAVA_HEAP_SIZE: 16384
        ADDITIONAL_MANAGER_OPTIONS: "-XX:+AlwaysPreTouch"
```

The heap sizes are in MiB.
Run `olab up` again to apply a changed value; the role restarts OpenNMS when `opennms.conf` changes.

### A setting the role does not expose

Use a post-deploy playbook.
The `opennms_core` role has no variable for the thread pools of Pollerd and Collectd, which are the `threads` attribute on the root element of `poller-configuration.xml` and `collectd-configuration.xml`.
This playbook sets both and restarts OpenNMS when a value changed:

```yaml
- name: Tune the Pollerd and Collectd thread pools
  hosts: core
  become: true
  vars:
    thread_pools:
      - {file: poller-configuration.xml, element: poller-configuration, threads: 100}
      - {file: collectd-configuration.xml, element: collectd-configuration, threads: 150}
  tasks:
    - name: Set the thread counts
      ansible.builtin.replace:
        path: "/opt/opennms/etc/{{ item.file }}"
        regexp: '(<{{ item.element }}\b[^>]*\bthreads=")\d+'
        replace: '\g<1>{{ item.threads }}'
      loop: "{{ thread_pools }}"
      notify: Restart opennms
  handlers:
    - name: Restart opennms
      ansible.builtin.service:
        name: opennms.service
        state: restarted
```

Save it as `playbooks/tune-threads.yml` next to the spec and list it:

```yaml
post_deploy:
  - playbooks/tune-threads.yml
```

OpenNMS restarts after the lab is up, so start a measurement after `olab up` returns.
A stock Horizon runs 30 Pollerd and 50 Collectd threads.
