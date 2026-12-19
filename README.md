# olab

[![CI](https://github.com/opennms-forge/olab/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/opennms-forge/olab/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/opennms-forge/olab)](https://github.com/opennms-forge/olab/releases/latest)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

olab brings OpenNMS labs up on a Proxmox VE host, a KVM host, VMware vSphere or a local container engine, and tears them down again.
You describe a lab in a small YAML spec: which components, which versions, which sizes and which networks.
olab creates the VMs with OpenTofu, configures them with the `indigo423.opennms` and `labmonkeys.nl6` Ansible collections, and writes an endpoints file that tells you where everything is.
On a container engine, olab runs the lab as a Compose project of application containers instead.
olab ships as a container image, so the only thing you install on your machine is Docker and a small wrapper script.

## Quickstart

Pick your provider.
Each page takes you from nothing to a running first lab.

- [KVM](website/docs/quickstart/kvm.md)
- [Proxmox VE](website/docs/quickstart/proxmox.md)
- [vSphere (vCenter)](website/docs/quickstart/vsphere.md)
- [Compose](website/docs/quickstart/compose.md)

## Install

olab runs from a container image, started by the wrapper script `olab`.
The wrapper needs:

- Linux or macOS.
  Windows is not supported.
- Docker.
  Podman and rootless Docker work too.
- `curl`, for the download below.
- `~/.local/bin` on your `PATH`.
- An `amd64` or `arm64` machine.

The [commands reference](website/docs/reference/commands/index.md#files) lists the files the wrapper mounts and the directory to run it from.

Download the wrapper from the release:

```sh
mkdir -p ~/.local/bin
curl -fsSL -o ~/.local/bin/olab https://github.com/opennms-forge/olab/releases/download/v0.14.0/olab
chmod 0755 ~/.local/bin/olab
```

To check the download, compare it with the checksums of the release:

```sh
curl -fsSL -o /tmp/checksums.txt https://github.com/opennms-forge/olab/releases/download/v0.14.0/checksums.txt
(cd ~/.local/bin && grep ' olab$' /tmp/checksums.txt | sha256sum -c -)
```

A good download prints `olab: OK`.
No output means the checksums have no line for the wrapper, which is not a pass.

The wrapper runs `ghcr.io/opennms-forge/olab` with the tag it was released with, for `linux/amd64` and `linux/arm64`.
The image is public, so the first run pulls it without a login:

```sh
olab --version
```

## Documentation

The user documentation lives in `website/docs`.
`make docs-serve` previews it as a site on your machine.

- [Quickstart](website/docs/quickstart/kvm.md): from nothing to a first lab, one page per provider.
- [Build your own lab](website/docs/build-your-own-lab/catalog.md): the catalog of ready-made specs, and how to write a spec, add a gateway or a monitoring VM, pin VMs to NUMA nodes and [add a component kind](website/docs/build-your-own-lab/add-a-kind.md).
- [Reference](website/docs/reference/commands/index.md): every `olab` command, every key of the [config file](website/docs/reference/configuration/config-file.md) and every field of a [lab spec](website/docs/reference/lab-specs/index.md).
- [Operations](website/docs/operations/pin-the-version.md): pin the olab version, [upgrade notes](website/docs/operations/upgrade-notes.md) and [known limitations](website/docs/operations/known-limitations.md).

## Development

olab follows the no42 ci-standard: the Makefile is the only interface, locally and in CI.
Install [mise](https://mise.run), then run `make setup`; it installs the pinned tools from `mise.toml`, the Python environment from `uv.lock`, OpenTofu and the collections.
Run `make help` for the development targets.
`make check` runs the format check, lint, tests and the wheel build, as the CI gate does.
`make image` builds the container image and `make image-smoke` checks it.
`make compose-check` validates the Compose catalog labs with the Compose in that image, so it needs the image from `make image` or `make image-smoke` first.

`make check-identifiers` rejects lab hostnames matching the regexes in `$OLAB_DENYLIST`, one per line.
Set `OLAB_DENYLIST` as a repository secret for CI and keep the patterns in `~/.config/olab/denylist` locally.
Never commit the patterns.

[CONTRIBUTING.md](CONTRIBUTING.md) describes how to propose a change, and [RELEASING.md](RELEASING.md) how a release is cut.
Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## License

olab is licensed under the [Apache License 2.0](LICENSE).
