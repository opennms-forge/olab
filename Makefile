# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
PYTHON ?= python3
VENV   := build/venv
BIN    := $(VENV)/bin
STAMP  := $(VENV)/.stamp
IMAGE  ?= olab:dev

.DEFAULT_GOAL := help
.PHONY: help venv check lint test check-identifiers image collections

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
	ANSIBLE_COLLECTIONS_PATH="$(CURDIR)/build/collections" $(BIN)/ansible-galaxy collection install -r ansible/requirements.yml -p build/collections

lint: $(STAMP) ## ruff, yamllint, ansible-lint and tofu fmt (when present)
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .
	git ls-files -z '*.yml' '*.yaml' | xargs -0 $(BIN)/yamllint -c .yamllint.yml
	@if [ -d ansible ]; then $(MAKE) --no-print-directory collections >/dev/null && ANSIBLE_COLLECTIONS_PATH="$(CURDIR)/build/collections" PATH="$(CURDIR)/$(BIN):$$PATH" $(BIN)/ansible-lint ansible; else echo "lint: no ansible/, skipping ansible-lint"; fi
	@if [ -d providers ]; then tofu fmt -check -recursive providers; else echo "lint: no providers/, skipping tofu fmt"; fi

test: $(STAMP) ## pytest, then tofu test per provider root (when present)
	$(BIN)/pytest -q
	@for d in providers/*/; do \
		[ -d "$$d" ] || { echo "test: no providers/, skipping tofu test"; break; }; \
		(cd "$$d" && tofu init -backend=false -input=false >/dev/null && tofu test) || exit 1; \
	done

check-identifiers: $(STAMP) ## Fail on lab identifiers in tracked files
	$(BIN)/python scripts/check-identifiers.py

image: ## Build the container image (Dockerfile arrives in a later task)
	@if [ -f Dockerfile ]; then docker build -t $(IMAGE) .; else echo "image: no Dockerfile yet"; fi
