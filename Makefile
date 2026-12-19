# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
#
# ci-standard root Makefile. Identical across repos except the ECOSYSTEMS and NAME lines.
# Public targets are declared here with a ## description and implemented in mk/<ecosystem>.mk.
# Every target is a double-colon rule so several ecosystems can stack recipes on one name.

# One or more of: go rust maven gradle python node container
ECOSYSTEMS := python container

.DEFAULT_GOAL := help
SHELL := /bin/sh
# The artifact name. Set it when it differs from the directory name.
NAME ?= olab
ifeq ($(origin VERSION),undefined)
VERSION := $(or $(shell git describe --tags --match 'v*' --always --dirty 2>/dev/null | sed 's/^v//'),dev)
endif
COMMIT_RANGE ?= origin/main..HEAD
export NAME VERSION

.PHONY: help setup fmt fmt-check lint test build check commitlint audit sast release-build image image-push image-scan sbom clean checksums cache-info

help: ## List public targets
	@sed -nE 's/^([a-z-]+):+[^#]*## (.*)$$/\1|\2/p' $(firstword $(MAKEFILE_LIST)) | awk -F'|' '{printf "%-14s %s\n", $$1, $$2}'

setup:: ## Install pinned toolchain and dependencies
	@command -v mise >/dev/null 2>&1 || { echo "error: mise not found; install it first (https://mise.run)" >&2; exit 1; }
	@# A Forgejo runner exports GITHUB_TOKEN, valid for that instance only. mise and cargo-binstall would send it to
	@# api.github.com, get 401, and fall back to rate-limited anonymous calls or to building tools from source.
	@# MISE_GITHUB_TOKEN, when the repository defines it, still reaches mise.
	@if [ -n "$$GITHUB_TOKEN" ] && [ "$${GITHUB_SERVER_URL:-https://github.com}" != "https://github.com" ]; then env -u GITHUB_TOKEN mise install; else mise install; fi
fmt:: ## Format code in place
fmt-check:: ## Fail if fmt would change anything
lint:: ## Static analysis, workflow lint, secret scan
test:: ## Run tests, JUnit XML in build/reports/
build:: ## Build for the host platform into build/
check:: fmt-check lint test build ## PR gate: fmt-check lint test build
commitlint:: ## Validate commits in COMMIT_RANGE
audit:: ## Dependency vulnerability check
sast:: ## Static security analysis
release-build:: ## Cross-platform artifacts and checksums into dist/
	@rm -rf dist
image:: ## Build the container image
image-push:: ## Build PLATFORMS and push the image
image-scan:: ## Scan the container image
sbom:: ## CycloneDX SBOM of the tree into dist/
clean:: ## Remove build/ and dist/

include $(foreach e,$(ECOSYSTEMS),mk/$(e).mk) mk/common.mk

# ---- olab -------------------------------------------------------------------
# Lines below the include are olab's. Public targets gain olab steps through double-colon rules.

# The release image name; the wrapper bin/olab runs it. The pipelines export IMAGE and sign $IMAGE@<digest>,
# so their value wins over this default.
ifneq ($(origin IMAGE),environment)
IMAGE := ghcr.io/opennms-forge/olab
endif
# olab reports this version; check-version and image-smoke compare against it.
OLAB_VERSION := $(shell sed -n 's/^__version__ = "\(.*\)"/\1/p' olab/__init__.py)
# The OpenTofu pin lives in the Dockerfile; `make tofu` reads it from there.
TOFU_VERSION      := $(shell sed -n 's/^ARG TOFU_VERSION=v//p' Dockerfile)
TOFU_SHA256_AMD64 := $(shell sed -n 's/^ARG TOFU_SHA256_AMD64=//p' Dockerfile)
TOFU_SHA256_ARM64 := $(shell sed -n 's/^ARG TOFU_SHA256_ARM64=//p' Dockerfile)
# A tofu already on PATH wins over the one `make tofu` installs.
export PATH := $(PATH):$(CURDIR)/build/bin
# Where trivy gets its vulnerability database. Its default is the first and the last. The first one can list a
# file it does not have yet, and trivy stops at a registry that answers DENIED, as ghcr.io did, so that one is last.
export TRIVY_DB_REPOSITORY ?= mirror.gcr.io/aquasec/trivy-db:2,public.ecr.aws/aquasecurity/trivy-db:2,ghcr.io/aquasecurity/trivy-db:2
# Empty builds and runs image-smoke for the host platform; set it to check another, e.g. linux/arm64.
PLATFORM ?=
DOCKER_PLATFORM = $(if $(PLATFORM),--platform $(PLATFORM))

.PHONY: tofu collections check-identifiers check-version image-smoke compose-check docs docs-serve

# The npm download cache and the site lockfile, for `make cache-info`.
CACHE_PATHS += ~/.npm
LOCKFILES += website/package-lock.json

setup::
	@$(MAKE) --no-print-directory tofu collections

build::
	@$(MAKE) --no-print-directory docs

lint::
	git ls-files -z '*.yml' '*.yaml' | xargs -0 $(UV) run --locked yamllint -c .yamllint.yml
	ANSIBLE_COLLECTIONS_PATH="$(CURDIR)/build/collections" $(UV) run --locked ansible-lint ansible
	tofu fmt -check -recursive providers
	@$(MAKE) --no-print-directory check-identifiers

test::
	@for d in providers/*/; do \
		(cd "$$d" && tofu init -backend=false -input=false >/dev/null && tofu test) || exit 1; \
	done

tofu: ## Install the pinned OpenTofu into build/bin when tofu is not on PATH
	@if command -v tofu >/dev/null 2>&1; then echo "tofu: using $$(command -v tofu)"; exit 0; fi; \
	set -eu; \
	case "$$(uname -s)-$$(uname -m)" in \
	  Linux-x86_64) arch=amd64; sum=$(TOFU_SHA256_AMD64) ;; \
	  Linux-aarch64|Linux-arm64) arch=arm64; sum=$(TOFU_SHA256_ARM64) ;; \
	  *) echo "tofu: no pinned build for $$(uname -s)-$$(uname -m), install OpenTofu $(TOFU_VERSION) yourself" >&2; exit 1 ;; \
	esac; \
	tgz="tofu_$(TOFU_VERSION)_linux_$$arch.tar.gz"; \
	mkdir -p build/bin build/dl; \
	curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o "build/dl/$$tgz" "https://github.com/opentofu/opentofu/releases/download/v$(TOFU_VERSION)/$$tgz"; \
	echo "$$sum  build/dl/$$tgz" | sha256sum -c -; \
	tar -xzf "build/dl/$$tgz" -C build/bin tofu; \
	rm -f "build/dl/$$tgz"; \
	tofu version

# --no-cache: parallel CI jobs share the galaxy response cache, and a concurrent run corrupts it.
# ansible-core does not retry a collection tarball download, so a reset connection gets three attempts.
collections: ## Install the pinned Ansible collections into build/collections
	@for i in 1 2 3; do \
	  ANSIBLE_COLLECTIONS_PATH="$(CURDIR)/build/collections" $(UV) run --locked ansible-galaxy collection install --no-deps --no-cache -r ansible/requirements.yml -p build/collections && exit 0; \
	  [ $$i = 3 ] && exit 1; \
	  echo "collections: install failed, attempt $$i of 3; retrying in 10 s" >&2; sleep 10; \
	done

check-identifiers: ## Fail on lab identifiers in tracked files (OLAB_DENYLIST adds hostname patterns)
	python3 scripts/check-identifiers.py

check-version: ## Fail unless TAG (vX.Y.Z) matches olab/__init__.py and bin/olab
	@test -n "$(TAG)" || { echo "check-version: TAG is required, for example TAG=v0.1.0" >&2; exit 2; }
	@if [ "$(TAG)" != "v$(OLAB_VERSION)" ]; then echo "check-version: tag is $(TAG) but olab/__init__.py has v$(OLAB_VERSION)" >&2; exit 1; fi; \
	w="$$(sed -n 's/^DEFAULT_VERSION=//p' bin/olab)"; \
	if [ "$(TAG)" != "v$$w" ]; then echo "check-version: tag is $(TAG) but bin/olab has DEFAULT_VERSION=$$w" >&2; exit 1; fi; \
	echo "check-version: $(TAG) matches olab/__init__.py and bin/olab"

image-smoke: ## Build the image for PLATFORM (default: host) and check olab, tofu, docker compose, collections and the catalog inside it
	$(DOCKER) build $(DOCKER_PLATFORM) --build-arg VERSION=$(VERSION) -f $(DOCKERFILE) -t $(IMAGE):$(IMAGE_TAG) .
	$(DOCKER) run --rm $(DOCKER_PLATFORM) $(IMAGE):$(IMAGE_TAG) --version | grep -Fx "olab $(OLAB_VERSION)"
	$(DOCKER) run --rm $(DOCKER_PLATFORM) --entrypoint tofu $(IMAGE):$(IMAGE_TAG) version
	$(DOCKER) run --rm $(DOCKER_PLATFORM) --entrypoint docker $(IMAGE):$(IMAGE_TAG) compose version
	$(DOCKER) run --rm $(DOCKER_PLATFORM) --entrypoint sh $(IMAGE):$(IMAGE_TAG) -c "ansible-galaxy collection list | grep -E 'indigo423.opennms|labmonkeys.nl6'"
	$(DOCKER) run --rm $(DOCKER_PLATFORM) --entrypoint python $(IMAGE):$(IMAGE_TAG) -c "import pyVmomi, requests"
	$(DOCKER) run --rm $(DOCKER_PLATFORM) $(IMAGE):$(IMAGE_TAG) validate -f /opt/olab/catalog/core.yml
	$(DOCKER) run --rm $(DOCKER_PLATFORM) --user 12345:12345 -e OLAB_HOST_USER=smoke --entrypoint /usr/local/bin/olab-entrypoint $(IMAGE):$(IMAGE_TAG) sh -c 'ssh -G localhost >/dev/null && test "$$USER" = smoke && test "$$(id -un)" = smoke'

# Runs in the image from `make image` or `make image-smoke`, so the check uses the olab, the catalog
# and the Compose that users run. The script comes in on stdin and renders into the container's /tmp:
# a job container that drives the host's Docker cannot bind-mount its own checkout.
# HOME gives the docker CLI a writable config directory.
compose-check: ## Validate every spec of the image's catalog that runs on Compose and the stack editor's bundles with the image's docker compose
	$(DOCKER) run --rm -i $(DOCKER_PLATFORM) -e HOME=/tmp --entrypoint python $(IMAGE):$(IMAGE_TAG) - /opt/olab/catalog /tmp/compose < scripts/compose-check.py

# `uv build` drops a .gitignore into dist/, which is not an artifact. The release pipeline
# runs `make checksums` again after the SBOM steps, so the sums never list it.
# The wrapper is a release asset, so nobody needs a checkout to install olab. That second
# `make checksums` is also what adds it to the sums.
release-build::
	@rm -f dist/.gitignore
	@install -m 0755 bin/olab dist/olab

# The site packages are installed by the targets that need them, not by `make setup`: every CI job
# runs setup, the release job with its tokens included, and only `make check` builds the site.
# Install scripts stay off, so a dependency cannot run code at install time.
website/node_modules/.package-lock.json: website/package-lock.json
	@$(call require,npm)
	cd website && npm ci --ignore-scripts

docs: website/node_modules/.package-lock.json ## Build the docs site into website/build
	cd website && npm run build

docs-serve: website/node_modules/.package-lock.json ## Preview the docs site on localhost
	cd website && npm run start

clean::
	rm -rf website/build website/.docusaurus website/node_modules
