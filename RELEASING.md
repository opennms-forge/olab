# Releasing

Versions follow [SemVer](https://semver.org/), derived from Conventional Commits.

## Cutting a release

1. Ensure CI on `main` is green.
2. Open a PR that sets `__version__` in `olab/__init__.py` and `DEFAULT_VERSION` in `bin/olab` to `X.Y.Z` (`chore(release): vX.Y.Z`) and merge it.
   The same PR moves the release download URLs to `vX.Y.Z`: two in the `README.md` install section and one in step 1 of each quickstart page.
   A test fails until they match `__version__`.
3. Run `RELEASE-CHECKLIST.md` on a Proxmox host and on a KVM host, and record each run in its History table.
4. Tag the merged bump commit: `git tag -a vX.Y.Z -m "vX.Y.Z" && git push origin vX.Y.Z`.
5. The `release` workflow runs the gates, then checks that the tag matches `__version__` (`make check-version`), runs the identifier guard with the `OLAB_DENYLIST` secret, and smoke-tests the image for `linux/amd64` and `linux/arm64`.
   A failure in any of these stops the release before anything is pushed.
6. It then builds the wheel, sdist and an SBOM, signs them, and pushes one manifest list for `linux/amd64` and `linux/arm64` to `code.no42.org/no42/olab`.
   Stable tags get the image tags `X.Y.Z`, `X.Y` and `latest`.
   It creates the Forgejo release with these files attached:
   - `olab`, the wrapper script
   - `olab-<version>-py3-none-any.whl` and `olab-<version>.tar.gz`
   - `checksums.txt`
   - `checksums.txt.sigstore.json`
   - `olab-<version>.cdx.json`
   - `olab-<version>-sbom.html`
7. The release is published right away with placeholder notes.
   Add curated notes (TL;DR, breaking changes, features, fixes, security and performance, maintenance) by editing the release in the Forgejo UI.

Prerelease tags (`vX.Y.Z-rc1`) are marked as prereleases and never move `latest`.

Every push to `main` publishes a preview image at `code.no42.org/no42/olab:rc`, for both platforms and signed.
The `rc` tag is mutable and overwritten on each build.
The same push refreshes the rolling `preview` prerelease with the wheel and sdist from the latest main commit.

## Signing and provenance

Images and `checksums.txt` are signed with key-based cosign.
The private key and its password are the repository secrets `COSIGN_PRIVATE_KEY` and `COSIGN_PASSWORD`.
Images are pushed as the user in the repository secret `REGISTRY_USERNAME` with its token `REGISTRY_TOKEN` (scope `write:package`), because the job token cannot push packages.
The public key is `cosign.pub` at the repo root.
Build provenance is not produced on Forgejo.
Signatures are not recorded in the public transparency log, so verification passes `--insecure-ignore-tlog`; trust rests on `cosign.pub` in this repository.

## Verifying signatures

    cosign verify --key cosign.pub --insecure-ignore-tlog code.no42.org/no42/olab:X.Y.Z

    cosign verify-blob --key cosign.pub --insecure-ignore-tlog --bundle checksums.txt.sigstore.json checksums.txt

## Runner

The release and preview jobs run on the no42 `python-26.04` label, whose job image carries the Docker CLI with buildx and reaches a Docker daemon.
That daemon's host must run arm64 binaries through QEMU (`qemu-user-binfmt` registered with binfmt_misc), because the arm64 image is built and tested under emulation.
`OLAB_DENYLIST` (optional) holds extra hostname patterns for `make check-identifiers`.
