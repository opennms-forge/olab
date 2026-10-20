# Releasing olab

1. Bump `__version__` in `olab/__init__.py` and `DEFAULT_VERSION` in `bin/olab` to the same value.
2. Run `make check`.
3. Run `docs/release-checklist.md` on a Proxmox host and on a KVM host.
4. Record each run in the checklist History table and in the release notes.
5. Tag the commit `vX.Y.Z`, matching `__version__`.
6. Push the tag.

The release workflow runs `make check-version`, then `make check`, then smoke-tests the image.
It pushes `git.no42.org/no42/olab:X.Y.Z` and `:latest`.
A tag that differs from `__version__` fails the workflow before anything is built.

## Secrets

- `OLAB_REGISTRY_TOKEN` (required): a Forgejo token with package write access, used to push the image.
- `OLAB_DENYLIST` (optional): extra hostnames for `make check-identifiers`.

## Runner

The image job needs a runner labelled `docker` that exposes a Docker daemon, through DinD or the host socket.
