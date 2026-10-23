# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
#
# Container image. Lint with hadolint, scan with trivy. The image is the artifact, so release-build adds nothing to dist/.
# CACHE_PATHS and LOCKFILES: none, the image build has no host-side cache.
DOCKER ?= docker
IMAGE ?= $(shell echo $(NAME) | tr 'A-Z' 'a-z')
IMAGE_TAG ?= $(if $(VERSION),$(VERSION),dev)
# Containerfile when present, else Dockerfile.
DOCKERFILE ?= $(firstword $(wildcard Containerfile Dockerfile))
# Platforms image-push builds into one manifest list. Set it below the include line for a single platform.
PLATFORMS ?= linux/amd64,linux/arm64
# The BuildKit image of image-push's builder, pinned like every other tool.
BUILDKIT_IMAGE ?= moby/buildkit:v0.33.1@sha256:cec9f139f45e93c5c69c60f8b07cfad9f43f4ef6b6a6cd917527fea5ff2e3dea

lint::
	@$(call require,hadolint)
	hadolint $(DOCKERFILE)

image::
	$(DOCKER) build --build-arg VERSION=$(VERSION) $${GIT_TOKEN:+--secret id=git_token,env=GIT_TOKEN} -f $(DOCKERFILE) -t $(IMAGE):$(IMAGE_TAG) .

# A multi-platform build cannot be loaded into the local image store, so image-push builds with its own
# docker-container builder, pushes, and writes the manifest-list digest to build/image-digest for signing.
# Concurrent jobs share the host daemon, so the builder name gets a random suffix, not a PID.
image-push::
	@mkdir -p build && rm -f build/image-digest build/image-metadata.json
	@b=ci-push-$$(od -An -N4 -tx4 /dev/urandom | tr -d ' '); trap '$(DOCKER) buildx rm $$b >/dev/null 2>&1 || true' EXIT; \
	$(DOCKER) buildx create --name $$b --driver docker-container --driver-opt image=$(BUILDKIT_IMAGE) --bootstrap >/dev/null || exit 1; \
	have=$$($(DOCKER) buildx inspect $$b | sed -n 's/^Platforms: *//p'); \
	for p in $$(echo $(PLATFORMS) | tr ',' ' '); do case ", $$have," in *", $$p,"*) ;; *) echo "image-push: the builder cannot build $$p; install QEMU binfmt handlers on the runner or set PLATFORMS" >&2; exit 1 ;; esac; done; \
	$(DOCKER) buildx build --builder $$b --platform $(PLATFORMS) --build-arg VERSION=$(VERSION) $${GIT_TOKEN:+--secret id=git_token,env=GIT_TOKEN} -f $(DOCKERFILE) -t $(IMAGE):$(IMAGE_TAG) --metadata-file build/image-metadata.json --push . && \
	sed -n 's/.*"containerimage.digest": *"\(sha256:[0-9a-f]*\)".*/\1/p' build/image-metadata.json > build/image-digest && \
	test -s build/image-digest && echo "image-push: $(IMAGE)@$$(cat build/image-digest) for $(PLATFORMS)"

image-scan::
	@$(call require,trivy)
	trivy image --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed $(IMAGE):$(IMAGE_TAG)
