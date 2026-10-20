# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
PYTHON ?= python3
VENV   := build/venv
BIN    := $(VENV)/bin
STAMP  := $(VENV)/.stamp
VERSION    ?= $(shell sed -n 's/^__version__ = "\(.*\)"/\1/p' olab/__init__.py)
IMAGE_REPO := git.no42.org/no42/olab
IMAGE      := $(IMAGE_REPO):$(VERSION)

# Pinned OpenTofu. This is the single source for `make tofu` and the Dockerfile.
TOFU_VERSION      := 1.13.1
TOFU_SHA256_AMD64 := 378ada19d4bc70c43732004e8159be771b23b9a5afdf059e5f8a2b3fa2c70a69
TOFU_SHA256_ARM64 := 9c1ef375aa1852db0b2888aa921b640c71f8140d4682aa4fec99378a64fa7dc3
# A tofu already on PATH wins over the one `make tofu` installs.
export PATH := $(PATH):$(CURDIR)/build/bin

.DEFAULT_GOAL := help
.PHONY: help venv tofu check lint test check-identifiers image image-smoke image-push check-version collections

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

venv: $(STAMP) ## Create the dev virtualenv

# uv when available: the no42 job images ship uv but not python3-venv.
$(STAMP): pyproject.toml requirements.txt requirements-dev.txt
	@if uv --version >/dev/null 2>&1; then \
	  uv venv --quiet --allow-existing --python $(PYTHON) $(VENV) && \
	  uv pip install --quiet --python $(BIN)/python -r requirements-dev.txt; \
	else \
	  $(PYTHON) -m venv $(VENV) && \
	  $(BIN)/pip install --quiet --upgrade pip && \
	  $(BIN)/pip install --quiet -r requirements-dev.txt; \
	fi
	touch $@

check: tofu lint test check-identifiers ## Run everything CI runs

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
	curl -fsSLo "build/dl/$$tgz" "https://github.com/opentofu/opentofu/releases/download/v$(TOFU_VERSION)/$$tgz"; \
	echo "$$sum  build/dl/$$tgz" | sha256sum -c -; \
	tar -xzf "build/dl/$$tgz" -C build/bin tofu; \
	rm -f "build/dl/$$tgz"; \
	tofu version

collections: $(STAMP) ## Install the pinned Ansible collections into build/collections
	ANSIBLE_COLLECTIONS_PATH="$(CURDIR)/build/collections" $(BIN)/ansible-galaxy collection install --no-deps -r ansible/requirements.yml -p build/collections

lint: $(STAMP) ## ruff, yamllint, ansible-lint and tofu fmt (when present)
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .
	git ls-files -z '*.yml' '*.yaml' | xargs -0 $(BIN)/yamllint -c .yamllint.yml
	@if [ -d ansible ]; then $(MAKE) --no-print-directory collections && ANSIBLE_COLLECTIONS_PATH="$(CURDIR)/build/collections" PATH="$(CURDIR)/$(BIN):$$PATH" $(BIN)/ansible-lint ansible; else echo "lint: no ansible/, skipping ansible-lint"; fi
	@if [ -d providers ]; then tofu fmt -check -recursive providers; else echo "lint: no providers/, skipping tofu fmt"; fi

test: $(STAMP) ## pytest, then tofu test per provider root (when present)
	$(BIN)/pytest -q
	@for d in providers/*/; do \
		[ -d "$$d" ] || { echo "test: no providers/, skipping tofu test"; break; }; \
		(cd "$$d" && tofu init -backend=false -input=false >/dev/null && tofu test) || exit 1; \
	done

check-identifiers: $(STAMP) ## Fail on lab identifiers in tracked files
	$(BIN)/python scripts/check-identifiers.py

image: ## Build the container image, tagged with the olab version
	docker build --build-arg OLAB_VERSION=$(VERSION) --build-arg TOFU_VERSION=$(TOFU_VERSION) --build-arg TOFU_SHA256_AMD64=$(TOFU_SHA256_AMD64) --build-arg TOFU_SHA256_ARM64=$(TOFU_SHA256_ARM64) -t $(IMAGE) .

image-smoke: image ## Build the image and check olab, tofu, collections and the catalog inside it
	docker run --rm $(IMAGE) --version | grep -Fx "olab $(VERSION)"
	docker run --rm --entrypoint tofu $(IMAGE) version
	docker run --rm --entrypoint sh $(IMAGE) -c "ansible-galaxy collection list | grep -E 'indigo423.opennms|labmonkeys.nl6'"
	docker run --rm $(IMAGE) validate -f /opt/olab/catalog/first-lab.yml

check-version: ## Fail unless TAG (vX.Y.Z) matches olab/__init__.py and bin/olab
	@test -n "$(TAG)" || { echo "check-version: TAG is required, for example TAG=v0.1.0" >&2; exit 2; }
	@v="$$(sed -n 's/^__version__ = "\(.*\)"/\1/p' olab/__init__.py)"; \
	if [ "$(TAG)" != "v$$v" ]; then echo "check-version: tag is $(TAG) but olab/__init__.py has v$$v" >&2; exit 1; fi; \
	w="$$(sed -n 's/^DEFAULT_VERSION=//p' bin/olab)"; \
	if [ "$(TAG)" != "v$$w" ]; then echo "check-version: tag is $(TAG) but bin/olab has DEFAULT_VERSION=$$w" >&2; exit 1; fi; \
	echo "check-version: $(TAG) matches olab/__init__.py and bin/olab"

image-push: ## Log in with REGISTRY_USER and OLAB_REGISTRY_TOKEN (env) and push :VERSION and :latest
	@test -n "$$REGISTRY_USER" && test -n "$$OLAB_REGISTRY_TOKEN" || { echo "image-push: REGISTRY_USER and OLAB_REGISTRY_TOKEN must be set" >&2; exit 2; }
	@printf '%s' "$$OLAB_REGISTRY_TOKEN" | docker login git.no42.org -u "$$REGISTRY_USER" --password-stdin
	docker push $(IMAGE)
	docker tag $(IMAGE) $(IMAGE_REPO):latest
	docker push $(IMAGE_REPO):latest
	docker logout git.no42.org
