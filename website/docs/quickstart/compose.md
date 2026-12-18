---
sidebar_position: 4
sidebar_label: Compose
---

# Quickstart: Compose

At the end you have OpenNMS Horizon Core, PostgreSQL and the nl6 network simulator running as containers on your own machine.
olab runs the lab as a Compose project on a local container engine.
A Compose lab needs no hypervisor.

## Before you start

- A container engine that serves the Docker Engine API 1.44 or newer, such as Docker Engine 25.
  Docker Engine, OrbStack, Colima and Rancher Desktop serve that API.
  Podman's compatible socket is untested.
- The Docker Compose plugin 2.23.1 or newer on your machine, to [restart a routed service](#restart-a-routed-service) and to run a [kept copy](#keep-the-lab-as-a-compose-project) of a lab.
  olab itself uses the Compose in its image.
- At least as much memory for the engine as the lab's containers add up to.
  The containers of `compose-core-single` add up to 8 GiB, those of `compose-minion-kafka` to 14 GiB and those of `compose-flows` to 20 GiB.
  Give the engine 16 GiB for `compose-minion-kafka` and 22 GiB for `compose-flows`.
  `olab up` compares the memory the engine reports with the lab's sum, and Docker Desktop reports a little less than its configured limit.
  `docker info --format '{{.MemTotal}}'` prints the reported value in bytes.
  On macOS the engine runs in a VM, so raise that VM's memory limit in the settings of your engine's app.
- On Linux, the Docker socket at `/var/run/docker.sock`, or `DOCKER_HOST` set to its `unix://` path.
  On macOS, the engine serves that path inside its VM, see [The Docker socket](#the-docker-socket).
- Internet access for the engine, to pull the images.
- On amd64, a CPU with AVX2, see [known limitations](../operations/known-limitations.md).

Compose labs are tested with OrbStack on macOS on arm64, and with Docker Engine on Ubuntu on arm64 and amd64.

## 1. Install olab

olab ships as a container image, run by a small wrapper script that you download from the release:

```sh
mkdir -p ~/.local/bin
curl -fsSL -o ~/.local/bin/olab https://code.no42.org/no42/olab/releases/download/v0.13.0/olab
chmod 0755 ~/.local/bin/olab
docker login code.no42.org
olab --version
```

## 2. Write the config

Write `~/.config/olab/config.yml` with this content:

```yaml
providers:
  compose: {}
default_provider: compose
```

A config with no other provider needs no SSH keys.
The [config reference](../reference/configuration/config-file.md#compose) lists the one optional key.
Then check that olab reaches the engine:

```sh
olab check --provider compose
```

## 3. Bring up the first lab

```sh
olab up -f /opt/olab/catalog/compose-core-single.yml --provider compose
olab endpoints compose-core-single
```

`olab up` checks the engine, the Compose version and the engine's memory first.
Then it renders the lab as a Compose project and waits until every container is healthy.
Its summary prints the OpenNMS URL, such as `http://127.0.0.1:18000/opennms/`.
Open it and log in with `admin`/`admin`.
olab publishes ports on `127.0.0.1` only, from 18000 to 18999, with a block of 100 per lab, so labs run side by side.
`olab endpoints` lists every container with its addresses and ports.
The Compose project is named `olab-compose-core-single`, and an engine app such as Docker Desktop or OrbStack shows it as one project.

## 4. Tear it down

```sh
olab down compose-core-single
```

This removes the containers with their networks and volumes, then the deployment state, and frees the subnets and ports.

## Restart a routed service

A Minion, or a Core with `routes: [{via: nl6}]`, reaches the nl6 devices through a route.
A helper service sets that route in the service's network namespace.
Restart such a service with Compose, from the lab's compose directory:

```sh
cd ~/.local/share/olab/deployments/compose-core-single/compose
docker compose restart core
```

A plain `docker restart` drops the route.
It stays gone until you run `docker compose restart` on the service.
nl6 forgets its simulated devices when it restarts.
Create them again with `POST /api/v1/devices` on the nl6 URL that `olab up` prints.
The [nl6 README](https://github.com/labmonkeys-space/nl6) describes the request.

No service has a restart policy, so the lab stays down after a reboot or an engine restart.
Run `olab up` with the same spec again to bring it back.

## Keep the lab as a Compose project

olab renders the lab into `~/.local/share/olab/deployments/<name>/compose/`.
The directory holds `compose.yml` and a `.env` file with the generated passwords.
It is plain Compose with no bind mounts, so a copy runs without olab.
Copy it while the lab is up, because `olab down` deletes it:

```sh
cp -R ~/.local/share/olab/deployments/compose-core-single/compose ~/my-lab
```

The copy keeps the project name `olab-<name>` from `compose.yml`.
Under that name, a later `olab up` of the same spec takes over the copy's containers, and `olab down` removes its volumes.
So after `olab down`, start the copy under a project name of its own:

```sh
cd ~/my-lab
docker compose -p my-lab up -d
```

Run every later `docker compose` command for the copy with the same `-p my-lab`.
Outside the olab container, Compose takes a variable exported in your shell over the line of the same name in `.env`.
So an exported `POSTGRES_PASSWORD` or `OPENNMS_DATASOURCE_DB_PASSWORD` replaces the password in `.env`.
The copy also keeps the subnets and host ports that olab allocated.
olab no longer reserves them, so the copy may collide with a lab you bring up later.

## The Docker socket

When the config has a `compose` provider, the wrapper mounts the host's Docker socket into the olab container.
Access to that socket is root on the host, so the olab container is root-equivalent on your machine.
Configure the `compose` provider only where you accept that.
On macOS the wrapper always mounts `/var/run/docker.sock`.
The engine resolves that path inside its own VM, not on your Mac.
The mount does not depend on `DOCKER_HOST` there.
On Linux the wrapper finds the socket at `/var/run/docker.sock`, or at the path of a `unix://` `DOCKER_HOST`.
Engines you select only with `docker context`, such as Docker Desktop for Linux, need `DOCKER_HOST` set to their socket.

## What a Compose lab refuses

A Compose lab runs application containers, with no VMs, no SSH and no Ansible.
`olab up` refuses a spec that needs any of them, and names the field:

- A `gateway` component, because a gateway is a VM that routes the lab networks to the outside.
- `measurement: true`, because containers share the engine with everything else, so olab cannot hold the lab still.
- `external` hosts and `post_deploy` playbooks, because Ansible configures both.
- The `monitoring` kind, because it is one VM for several apps.
  On compose, `grafana`, `prometheus`, `pyroscope`, `kafbat` and `pgadmin` are [kinds of their own](../reference/lab-specs/components.md#on-compose).
- A component without `networks`, because a container gets its address on a lab network.
- A component name that ends in `-init`, `-route` or `-route-` and a number, because olab names its helper containers that way.
- A component `version` that is not an image tag, such as one with a space, a `/` or a `$`.
- A `postgresql` version below 18, because the data volume follows the layout of the 18 images.
- Component `vars` that olab does not translate for containers.
- A translated var whose value is not a string or a number on one line.
- More than 100 published ports, because each lab owns a block of 100 host ports.

olab translates these vars:

- On the Core, `JAVA_HEAP_SIZE`, `JAVA_INITIAL_HEAP_SIZE` and `ADDITIONAL_MANAGER_OPTIONS` in `opennms_jvm_conf`.
  Both heap sizes are whole MiB, such as `2048`, as on a VM.
  Without `JAVA_HEAP_SIZE`, the heap is half the component's memory.
- On the Minion and the Sentinel, `location` in `opennms_minion_controller` and `opennms_sentinel_controller`.

## Next

- Pick a bigger Compose lab from the [catalog](../build-your-own-lab/catalog.md#compose-minion-kafka).
- Read what the `compose` block takes in the [config reference](../reference/configuration/config-file.md#compose).
- Read [how Compose labs work](../build-your-own-lab/compose-labs.md).
