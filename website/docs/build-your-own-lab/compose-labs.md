---
sidebar_position: 7
---

# How Compose labs work

A Compose lab runs a lab spec as containers in one Compose project on your container engine.
Any engine that serves the Docker Engine API runs it.
This page explains why it is built that way.
The [Compose quickstart](../quickstart/compose.md) shows how to bring one up.
To get a stack that runs without olab, use the [stack editor](stack-editor.md).

## A Compose project, not an OpenTofu root

On Proxmox, KVM and vSphere, olab renders inputs for an OpenTofu root, and OpenTofu creates the VMs.
For a Compose lab, olab renders a Compose project and runs `docker compose up --wait`.

- Compose starts a service only when the services it depends on are healthy.
  With OpenTofu, olab would have to build that ordering itself.
- The rendered `compose.yml` is plain Compose.
  You can read it and run `docker compose ps`, `logs`, `exec` and `restart` in the lab's compose directory.
- A copy of the project runs without olab, as [Keep the lab as a Compose project](../quickstart/compose.md#keep-the-lab-as-a-compose-project) describes.
- An engine app such as Docker Desktop or OrbStack shows the lab as one project.

The OpenTofu provider for Docker is maintained by the community, and its inputs would differ from the VM inputs anyway.
The price of Compose is that a Compose lab has no `tofu plan` diff.
The olab image also carries the Docker CLI and the Compose plugin.

## Application images, not VMs in containers

Each component runs from the image its project publishes, such as `opennms/horizon`, `opennms/minion`, `postgres` or `apache/kafka`.
olab does not run systemd containers and configure them with Ansible over SSH.

- Privileged systemd containers run badly on Docker Desktop for Mac.
- The published images are how people run OpenNMS in containers, so a Compose lab behaves like those setups.

The price is a container recipe per kind in olab: image, environment, configuration files and healthcheck.
It repeats in a container what the Ansible role does on a VM.
Configuration files go into the project as Compose `configs` with their content inline, so the project needs no files from your disk.
Component `vars` are Ansible role variables, so olab translates only a few of them for containers.

## The route to the nl6 devices

nl6 answers for the simulated devices, 10.42.0.0/16 by default.
A Minion, or a Core with `routes: [{via: nl6}]`, needs a route to that range through nl6.
The OpenNMS images have no `ip` tool and do not run as root, so the container cannot set the route itself.

For each routed service, olab adds a helper service named `<service>-route`.
The helper runs `busybox` in the service's network namespace and holds the `NET_ADMIN` capability.
The routed service itself gets no extra capability.
The helper sets the route and keeps running, and its healthcheck tests that the route is still there.
`olab up` waits until every service is healthy, so it fails when a route is missing.
A lab that comes up healthy can reach its devices.

A route lives in the network namespace of a container, and a restart gives the container a new one.
The helper depends on its service with `restart: true`.
So `docker compose restart <service>` restarts the helper too, and the helper sets the route again.
A plain `docker restart` restarts only the service, and the route stays gone.
For the same reason no service has a restart policy.
[Restart a routed service](../quickstart/compose.md#restart-a-routed-service) shows the commands.

## What a Compose lab refuses

A Compose lab has no VMs, no SSH and no Ansible.
`olab up` refuses a spec that needs any of them and names the field.
The quickstart lists [what a Compose lab refuses](../quickstart/compose.md#what-a-compose-lab-refuses), with the reason for each.

olab refuses instead of skipping, because a lab without its gateway, its playbooks or its role variables is not the lab the spec describes.
A skipped part would only show up later, as a lab that behaves differently from the same spec on a hypervisor.
