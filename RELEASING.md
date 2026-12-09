# Releasing

This file describes releases of the GitHub fork `opennms-forge/olab`.
The fork releases the versions upstream has released, so the version number is never set here.
Versions follow [SemVer](https://semver.org/), derived from Conventional Commits.

## Cutting a release

1. Sync the upstream release into `main`.
   The sync brings the `chore(release): vX.Y.Z` commit, which sets `__version__` in `olab/__init__.py` and `DEFAULT_VERSION` in `bin/olab`.
   That commit also moves the release download URLs in `README.md` and the quickstart pages to `vX.Y.Z`.
   Keep `github.com/opennms-forge/olab` as their host when you resolve the merge; a test fails otherwise.
2. Ensure the `ci` and `preview` runs of that commit on `main` are green.
3. Tag the commit on GitHub: `git push github <commit>:refs/tags/vX.Y.Z`.
   The tag is created on GitHub only and is lightweight, because a clone that also holds the upstream tag `vX.Y.Z` cannot hold a second tag of that name.
4. The `release` workflow runs the gates, then checks that the tag matches `__version__` (`make check-version`) and smoke-tests the image for `linux/amd64` and `linux/arm64`.
   A failure in any of these stops the release before anything is pushed.
5. It then builds the wheel, sdist and an SBOM, signs them, and pushes one manifest list for `linux/amd64` and `linux/arm64` to `ghcr.io/opennms-forge/olab`.
   Stable tags get the image tags `X.Y.Z`, `X.Y` and `latest`.
   It creates a **draft** GitHub Release with these files attached:
   - `olab`, the wrapper script
   - `olab-<version>-py3-none-any.whl` and `olab-<version>.tar.gz`
   - `checksums.txt`
   - `checksums.txt.sigstore.json`
   - `olab-<version>.cdx.json`
   - `olab-<version>-sbom.html`
6. Add curated notes (TL;DR, breaking changes, features, fixes, security and performance, maintenance) and publish: `gh release edit vX.Y.Z --notes-file notes.md --draft=false`.

Prerelease tags (`vX.Y.Z-rc1`) are marked as prereleases and never move `latest`.

Every push to `main` publishes a preview image at `ghcr.io/opennms-forge/olab:rc`, for both platforms and signed.
The `rc` tag is mutable and overwritten on each build.
The same push refreshes the rolling `preview` prerelease with the wheel and sdist from the latest main commit.

## When the image scan stops a release

The release and preview jobs scan the `linux/amd64` image before they push.
A HIGH or CRITICAL finding with a fix available stops the job, and nothing is pushed, signed or released.
An error of trivy itself, such as a failed database download, stops the job the same way: rerun the job, nothing was published.

For a finding:

- Fix the finding upstream and sync it, or accept it with a dated entry and a reason in `.trivyignore`.
- The tag `vX.Y.Z` stays where it is, because tags never move.
- Cut the release again as the next patch version.

## Signing and provenance

Images and `checksums.txt` are signed with cosign keyless signing, using the GitHub OIDC identity of the `release` workflow.
Build provenance is attested with `actions/attest-build-provenance`.
`cosign.pub` at the repo root belongs to the upstream releases and does not verify the fork's.

## Verifying signatures

    cosign verify ghcr.io/opennms-forge/olab:X.Y.Z \
      --certificate-identity-regexp 'https://github.com/opennms-forge/olab/\.github/workflows/release\.yml@.*' \
      --certificate-oidc-issuer https://token.actions.githubusercontent.com

    cosign verify-blob --bundle checksums.txt.sigstore.json \
      --certificate-identity-regexp 'https://github.com/opennms-forge/olab/\.github/workflows/release\.yml@.*' \
      --certificate-oidc-issuer https://token.actions.githubusercontent.com \
      checksums.txt

    gh attestation verify <file> --repo opennms-forge/olab
