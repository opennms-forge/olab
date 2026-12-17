---
sidebar_position: 8
---

# Build a stack with the editor

The stack editor turns a few clicks into an OpenNMS stack that runs with plain Docker Compose.
Nobody has to write a lab spec, and the machine that runs the stack does not need olab.
Use it to try out OpenNMS on your own machine.

## Before you start

- `olab web` needs no config and no container engine to serve the editor.
- The machine that runs the stack needs Docker Compose 2.26.1 or newer, and the memory the page shows.
- On amd64 that machine needs a CPU with AVX2, see [known limitations](../operations/known-limitations.md).
- The first start needs internet access, for the images and for the plugin that writes metrics to the store.

## 1. Pick the components

```sh
olab web
```

Open `http://127.0.0.1:8480/editor`, or click Stack editor on any page of [`olab web`](../reference/commands/web.md).

| Component | In the stack | What it brings in |
|---|---|---|
| Core | always | |
| PostgreSQL | always | |
| VictoriaMetrics or Mimir | exactly one | |
| Minion | optional | Kafka |
| Elasticsearch | optional | |
| Sentinel | optional | Kafka and Elasticsearch |

Every component starts at its smallest size.
Raise the CPUs and the memory in its row.
The Java heap of the Core, the Minion, the Sentinel, Kafka and Elasticsearch is half of their memory.

The versions are fixed for each olab release, so the same olab always builds the same stack.
VictoriaMetrics keeps metrics for 30 days.

## 2. Download and start the stack

Click Download, then unpack the file and start the stack:

```sh
tar xpzf opennms.tar.gz
cd opennms
docker compose up -d --wait
```

The `p` keeps the file modes, so the containers can read their config whatever your umask is.
The command returns when every container is healthy, which takes a few minutes the first time.
Open `http://127.0.0.1:8980/opennms/` and log in with `admin`/`admin`.

The directory has the name you gave the stack:

| Path | What it holds |
|---|---|
| `compose.yml` | The services, their sizes, networks and ports |
| `.env` | The generated database passwords, readable for you only |
| `core/etc/`, `minion/etc/`, `sentinel/etc/` | The config that goes on top of the defaults of the image |
| `core/init.sh` | The script that prepares the Core before it starts |
| `kafka/`, `mimir/` | The config file of Kafka and of Mimir |

## 3. Reach the services

All ports are on `127.0.0.1`.

| Port | Service |
|---|---|
| 8980 | Core web UI |
| 8101 | Core Karaf shell |
| 8201 | Minion Karaf shell |
| 8301 | Sentinel Karaf shell |
| 9200 | Elasticsearch API |

Open a Karaf shell with the password `admin`:

```sh
ssh -p 8101 admin@127.0.0.1
```

When another program holds one of the ports, change the first number of its pair in `compose.yml`.

## Change a setting

Edit a file in the config directory of the service, or add one, then restart the service:

```sh
docker compose restart core
```

On Linux, every user must be able to read a file you add, or the service stops at the restart.
With a strict umask such as 077, run `chmod a+r` on the new file first.

Deleting a file from `core/etc/` does not undo its setting.
The Core keeps a copy in its `core-etc` volume, so set the value back instead.

## Change the size of a component

Change `cpus` and `memory` of the service in `compose.yml`, and set its heap to half of the memory:

| Service | Where the heap is set |
|---|---|
| Core | `JAVA_OPTS` |
| Minion | `JAVA_MIN_MEM` and `JAVA_MAX_MEM` |
| Sentinel | `JAVA_MIN_MEM` and `JAVA_MAX_MEM` |
| Kafka | `KAFKA_HEAP_OPTS` |
| Elasticsearch | `ES_JAVA_OPTS` |

Then apply the change:

```sh
docker compose up -d --wait
```

The data stays.
You can also download the stack again with the new sizes.
Keep the old `.env` in that case, because the database keeps the old passwords.

## Change the components or update the stack

Remove the old stack first, then start the new download.
This deletes all of its data:

```sh
docker compose down -v
```

The Core's volumes would otherwise keep the settings of a component that is gone.
The same holds for a stack from a newer olab release.

## Remove the stack

Remove the containers, the networks and all data, then delete the directory:

```sh
docker compose down -v
cd ..
rm -r opennms
```

The images stay on the machine.

## What a stack does not do

- One machine runs one stack at a time, because every stack has the same ports and subnets.
  A stack and a [Compose lab](compose-labs.md) run side by side, as long as [`internal.cidr`](../reference/configuration/config-file.md#compose) in the config does not overlap `198.19.0.0/16`.
- It receives no traps, syslog messages or flows from outside, because those ports are not published.
  The Core still polls every device your machine can reach.
- It is not made for a server.
  The ports answer on the machine itself only, and nothing restarts after a reboot.
  Run `docker compose up -d --wait` again to bring the stack back.
