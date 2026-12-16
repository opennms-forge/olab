# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
FROM python:3.14-slim-bookworm@sha256:b295aff0442bf828c71e01c8e6f4eab2076635fd84acc31099132efda6baffb7

# The single source of the OpenTofu pin, as the release tag; the Makefile reads it for `make tofu`.
# Renovate moves the version and both checksums from the release's SHA256SUMS file.
# The comment above the arm64 checksum repeats the version, so each checksum is its own Renovate dependency.
ARG TOFU_VERSION=v1.13.11
ARG TOFU_SHA256_AMD64=a1a6709a90d0e83a8ad8108df9a1aeec7e9d33127670e5a4ccbe244125a79e44
# OpenTofu v1.13.11 linux_arm64
ARG TOFU_SHA256_ARM64=f161e2190a1b1c743748bc73acb2a0d9f139e01334d10fbf5213ced0cf7484aa
# The Compose plugin runs Compose labs on the engine behind the mounted socket.
# Renovate moves the Compose version and both checksums from the release's checksums.txt file.
ARG COMPOSE_VERSION=v5.8.1
ARG COMPOSE_SHA256_AMD64=cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359
# Docker Compose v5.8.1 linux_arm64
ARG COMPOSE_SHA256_ARM64=e169103deb35aa6633a78eca0a2a0658275d573dd689a33c839c71badfa00cce
ARG TARGETARCH
# Build version from `make image` (git describe); olab itself reports olab/__init__.py.
ARG VERSION=dev
LABEL org.opencontainers.image.version="${VERSION}"

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# git is for ansible-galaxy git installs, openssh-client for Ansible and the SSH wait,
# libnss-wrapper gives the caller's UID a passwd entry (docker/entrypoint.sh).
# Unpinned on purpose: each base-image refresh brings the current Debian security fixes.
# The upgrade takes fixes Debian ships before the base image is rebuilt, which image-scan would flag.
# hadolint ignore=DL3008
RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends ca-certificates curl git libnss-wrapper openssh-client \
 && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    case "${TARGETARCH:-amd64}" in \
      amd64) sum="$TOFU_SHA256_AMD64" ;; \
      arm64) sum="$TOFU_SHA256_ARM64" ;; \
      *) echo "unsupported architecture ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    tgz="tofu_${TOFU_VERSION#v}_linux_${TARGETARCH:-amd64}.tar.gz"; \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o "/tmp/$tgz" "https://github.com/opentofu/opentofu/releases/download/${TOFU_VERSION}/$tgz"; \
    echo "$sum  /tmp/$tgz" | sha256sum -c -; \
    tar -xzf "/tmp/$tgz" -C /usr/local/bin tofu; \
    rm "/tmp/$tgz"; \
    tofu version

# The docker CLI for Compose labs: a static binary, so the musl-based image's copy runs here.
# Only the client; the engine stays on the host.
COPY --from=docker.io/library/docker:29.10.2-cli@sha256:cc8dfc3346c62e18fef4a763004e6a4a09edbe23c2796b5a531bc416fea27439 /usr/local/bin/docker /usr/local/bin/docker
RUN set -eu; \
    case "${TARGETARCH:-amd64}" in \
      amd64) arch=x86_64; sum="$COMPOSE_SHA256_AMD64" ;; \
      arm64) arch=aarch64; sum="$COMPOSE_SHA256_ARM64" ;; \
      *) echo "unsupported architecture ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    plugin=/usr/local/lib/docker/cli-plugins/docker-compose; \
    mkdir -p "${plugin%/*}"; \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o "$plugin" "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-$arch"; \
    echo "$sum  $plugin" | sha256sum -c -; \
    chmod 0755 "$plugin"; \
    docker --version; \
    docker compose version

ENV OLAB_HOME=/opt/olab \
    OLAB_COLLECTIONS=/opt/olab/collections \
    ANSIBLE_COLLECTIONS_PATH=/opt/olab/collections \
    TF_PLUGIN_CACHE_DIR=/opt/olab/tofu-plugins \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Runtime dependencies come from uv.lock, so the image runs the versions CI tested.
COPY --from=ghcr.io/astral-sh/uv:0.13.16@sha256:492bbd8e3e2c99944a4c1d7b27710e89394d969552b744997797029223094c09 /uv /usr/local/bin/uv
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY olab olab
RUN uv export --frozen --no-dev --no-emit-project --no-hashes -o /tmp/requirements.txt \
 && uv pip install --system --no-cache -r /tmp/requirements.txt \
 && uv pip install --system --no-cache --no-deps . \
 && rm -rf /src /tmp/requirements.txt /usr/local/bin/uv

# olab installs with uv and never runs pip. The base image's pip, its vendored libraries and the bundled
# ensurepip wheels carry CVEs the image would otherwise ship.
RUN python -m pip uninstall --yes --quiet pip \
 && rm -rf /usr/local/lib/python3.*/ensurepip/_bundled /usr/local/bin/pip*

COPY ansible /opt/olab/ansible
# --no-cache: after a transient Galaxy error, ansible-core's retry reads the empty cache entry the failed
# request left behind and aborts with "Missing expected 'results' in ansible-galaxy cache".
# ansible-core does not retry a collection tarball download, so a reset connection gets three attempts.
RUN for i in 1 2 3; do \
      ansible-galaxy collection install --no-deps --no-cache \
        -r /opt/olab/ansible/requirements.yml -p /opt/olab/collections && break; \
      [ "$i" = 3 ] && exit 1; \
      echo "collection install failed, attempt $i of 3; retrying in 10 s" >&2; sleep 10; \
    done

# Fetch provider plugins once into the cache. The committed lock files decide the versions.
COPY providers /opt/olab/providers
RUN mkdir -p "$TF_PLUGIN_CACHE_DIR" \
 && for d in /opt/olab/providers/*/; do \
      tofu -chdir="$d" init -backend=false -input=false && rm -rf "$d/.terraform" || exit 1; \
    done

COPY catalog /opt/olab/catalog

COPY docker/entrypoint.sh /usr/local/bin/olab-entrypoint

WORKDIR /work
# bin/olab runs the container as the caller's UID; this default only applies to a plain docker run.
# HOME is container-local and writable; the host paths arrive as OLAB_HOST_HOME, OLAB_CONFIG and OLAB_STATE_DIR.
ENV HOME=/tmp/olab-home
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/olab-entrypoint", "olab"]
