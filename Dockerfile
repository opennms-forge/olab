# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
FROM python:3.14-slim-bookworm@sha256:945c2676dc2b18e0c1f16879244122c57c0ffede60006bf3df159c507a31bcae

# The single source of the OpenTofu pin; the Makefile reads it for `make tofu`.
ARG TOFU_VERSION=1.13.1
ARG TOFU_SHA256_AMD64=378ada19d4bc70c43732004e8159be771b23b9a5afdf059e5f8a2b3fa2c70a69
ARG TOFU_SHA256_ARM64=9c1ef375aa1852db0b2888aa921b640c71f8140d4682aa4fec99378a64fa7dc3
ARG TARGETARCH
# Build version from `make image` (git describe); olab itself reports olab/__init__.py.
ARG VERSION=dev
LABEL org.opencontainers.image.version="${VERSION}"

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# git is for ansible-galaxy git installs, openssh-client for Ansible and the SSH wait.
# Unpinned on purpose: each base-image refresh brings the current Debian security fixes.
# hadolint ignore=DL3008
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git openssh-client \
 && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    case "${TARGETARCH:-amd64}" in \
      amd64) sum="$TOFU_SHA256_AMD64" ;; \
      arm64) sum="$TOFU_SHA256_ARM64" ;; \
      *) echo "unsupported architecture ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    tgz="tofu_${TOFU_VERSION}_linux_${TARGETARCH:-amd64}.tar.gz"; \
    curl -fsSLo "/tmp/$tgz" "https://github.com/opentofu/opentofu/releases/download/v${TOFU_VERSION}/$tgz"; \
    echo "$sum  /tmp/$tgz" | sha256sum -c -; \
    tar -xzf "/tmp/$tgz" -C /usr/local/bin tofu; \
    rm "/tmp/$tgz"; \
    tofu version

ENV OLAB_HOME=/opt/olab \
    OLAB_COLLECTIONS=/opt/olab/collections \
    ANSIBLE_COLLECTIONS_PATH=/opt/olab/collections \
    TF_PLUGIN_CACHE_DIR=/opt/olab/tofu-plugins \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Runtime dependencies come from uv.lock, so the image runs the versions CI tested.
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /usr/local/bin/uv
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY olab olab
RUN uv export --frozen --no-dev --no-emit-project --no-hashes -o /tmp/requirements.txt \
 && uv pip install --system --no-cache -r /tmp/requirements.txt \
 && uv pip install --system --no-cache --no-deps . \
 && rm -rf /src /tmp/requirements.txt /usr/local/bin/uv

COPY ansible /opt/olab/ansible
RUN ansible-galaxy collection install --no-deps \
      -r /opt/olab/ansible/requirements.yml -p /opt/olab/collections

# Fetch provider plugins once into the cache. The committed lock files decide the versions.
COPY providers /opt/olab/providers
RUN mkdir -p "$TF_PLUGIN_CACHE_DIR" \
 && for d in /opt/olab/providers/*/; do \
      tofu -chdir="$d" init -backend=false -input=false && rm -rf "$d/.terraform" || exit 1; \
    done

COPY catalog /opt/olab/catalog

WORKDIR /work
ENTRYPOINT ["olab"]
