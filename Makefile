# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
PYTHON ?= python3
VENV   := build/venv
BIN    := $(VENV)/bin
STAMP  := $(VENV)/.stamp
VERSION    ?= $(shell sed -n 's/^__version__ = "\(.*\)"/\1/p' olab/__init__.py)
IMAGE_REPO := git.no42.org/no42/olab
IMAGE      := $(IMAGE_REPO):$(VERSION)

.DEFAULT_GOAL := help
.PHONY: help venv check lint test check-identifiers image image-smoke image-push check-version collections

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

venv: $(STAMP) ## Create the dev virtualenv

$(STAMP): pyproject.toml requirements.txt requirements-dev.txt
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install --quiet --upgrade pip
	$(BIN)/pip install --quiet -r requirements-dev.txt
	touch $@

check: lint test check-identifiers ## Run everything CI runs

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
	docker build --build-arg OLAB_VERSION=$(VERSION) -t $(IMAGE) .

image-smoke: image ## Build the image and check olab, tofu, collections and the catalog inside it
	docker run --rm $(IMAGE) --version | grep -Fx "olab $(VERSION)"
	docker run --rm --entrypoint tofu $(IMAGE) version
	docker run --rm --entrypoint sh $(IMAGE) -c "ansible-galaxy collection list | grep -E 'indigo423.opennms|labmonkeys.nl6'"
	docker run --rm $(IMAGE) validate -f /opt/olab/catalog/first-lab.yml

check-version: ## Fail unless TAG (vX.Y.Z) matches olab/__init__.py
	@test -n "$(TAG)" || { echo "check-version: TAG is required, for example TAG=v0.1.0" >&2; exit 2; }
	@v="$$(sed -n 's/^__version__ = "\(.*\)"/\1/p' olab/__init__.py)"; \
	if [ "$(TAG)" != "v$$v" ]; then echo "check-version: tag is $(TAG) but olab/__init__.py has v$$v" >&2; exit 1; fi; \
	echo "check-version: $(TAG) matches olab/__init__.py"

image-push: ## Log in with REGISTRY_USER and OLAB_REGISTRY_TOKEN (env) and push :VERSION and :latest
	@test -n "$$REGISTRY_USER" && test -n "$$OLAB_REGISTRY_TOKEN" || { echo "image-push: REGISTRY_USER and OLAB_REGISTRY_TOKEN must be set" >&2; exit 2; }
	@printf '%s' "$$OLAB_REGISTRY_TOKEN" | docker login git.no42.org -u "$$REGISTRY_USER" --password-stdin
	docker push $(IMAGE)
	docker tag $(IMAGE) $(IMAGE_REPO):latest
	docker push $(IMAGE_REPO):latest
	docker logout git.no42.org
