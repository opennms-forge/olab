# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
FROM python:3.12-slim-bookworm@sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258

ARG OLAB_VERSION=0.1.0.dev0
ARG TOFU_VERSION=1.13.1
ARG TOFU_SHA256_AMD64=378ada19d4bc70c43732004e8159be771b23b9a5afdf059e5f8a2b3fa2c70a69
ARG TOFU_SHA256_ARM64=9c1ef375aa1852db0b2888aa921b640c71f8140d4682aa4fec99378a64fa7dc3
ARG TARGETARCH

# git is for ansible-galaxy git installs, openssh-client for Ansible and the SSH wait.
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

WORKDIR /src
COPY pyproject.toml requirements.txt README.md LICENSE ./
COPY ansible/constraints.txt ansible/constraints.txt
COPY olab olab
RUN sed -i "s/^__version__ = .*/__version__ = \"${OLAB_VERSION}\"/" olab/__init__.py \
 && pip install -r requirements.txt -c ansible/constraints.txt ansible-core . \
 && rm -rf /src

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
