# Releasing olab

1. Bump `__version__` in `olab/__init__.py` and `DEFAULT_VERSION` in `bin/olab` to the same value.
2. Run `make check`.
3. Run `docs/release-checklist.md` on a Proxmox host and on a KVM host.
4. Record each run in the checklist History table and in the release notes.
5. Tag the commit `vX.Y.Z`, matching `__version__`.
6. Push the tag.

The release workflow runs `make check-version`, then `make check`, then smoke-tests the image.
It pushes `git.no42.org/no42/olab:X.Y.Z` and `:latest` as manifest lists for `linux/amd64` and `linux/arm64`, after both platforms pass the smoke test.
A tag that differs from `__version__` fails the workflow before anything is built.

## Secrets

- `OLAB_REGISTRY_TOKEN` (required): a Forgejo token with package write access, used to push the image.
- `OLAB_DENYLIST` (optional): extra hostnames for `make check-identifiers`.

## Runner

CI and the release check run on the no42 `python-26.04` runner label.
The image job runs on the `ubuntu-26.04` label, whose job image carries the Docker CLI with buildx; the runner must give it access to a Docker daemon.
That daemon's host must run arm64 binaries through QEMU (`qemu-user-binfmt` registered with binfmt_misc), because the arm64 image is built and tested under emulation.
