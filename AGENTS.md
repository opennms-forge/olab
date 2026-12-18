# AGENTS.md

## Commands

- `make setup` first: mise installs the pinned tools from `mise.toml`, uv the locked Python environment, then OpenTofu and the collections.
- `make check`: format check, lint (ruff, hadolint, actionlint, zizmor, gitleaks, yamllint, ansible-lint, `tofu fmt`, identifier guard), tests (pytest, `tofu test`) and the wheel build.
  CI also runs `make commitlint`, `make audit` and `make image-smoke`.
- One test: `uv run pytest tests/test_wiring.py::test_nic_name`.
- The Makefile is the ci-standard contract: never edit `mk/` or the root Makefile above the `include` line; olab's targets go below it.
- `make image-smoke`: build the image for the host and check it.
  `PLATFORM=linux/amd64` checks another platform.
- `make compose-check`: render every catalog spec that runs on Compose in the image and validate it with the image's Compose.
  It needs the image from `make image` or `make image-smoke` first.
- `make docs` builds the user docs site from `website/`, and `make docs-serve` previews it.
  Both install the site packages on first use, with `npm ci --ignore-scripts`; `make setup` does not, so jobs that never build the site run no npm.
  `make check` includes the build, and a broken link fails it.
- `make help` lists every target.
  CI calls make targets only, never the tools directly.

## Architecture

- `olab/cli.py` drives `up`: load spec and config, `allocate.py` reserves addresses, VM ids and VLANs, `tofu.py` renders inputs for the OpenTofu root in `providers/<provider>/`, then `inventory.py` and `wiring.py` build the Ansible inventory for `ansible/site.yml`, and `endpoints.py` writes the summary.
- With the `compose` provider, `cmd_up` returns early: `compose.py` checks the spec, renders the lab as one Compose project of application images and runs `docker compose up --wait`, with no OpenTofu, SSH or Ansible.
- The roles for the monitoring VM and the gateway (`olab_monitoring`, `olab_gateway`) live in `ansible/roles/`, by decision.
  Every other component comes from the pinned collections in `ansible/requirements.yml`.
- Users run olab through `bin/olab`, which runs the container image.
  Code changes reach `bin/olab` only after `make image`.

## Issues and PRs

- The repository is on Forgejo at code.no42.org.
  Use `fj`, not `gh`.
- File issues with `fj issue create --no-template --body-file <file> "<title>"`, using the sections of the issue forms.
  Do not use `--template`: fj then expects its own form format and creates the issue even from an unedited form.
- Label with `fj issue edit <n> labels -a <label>`.
  `priority/p1` to `priority/p4` are exclusive.
- Open PRs with `fj pr create --base main --head <branch> --body-file <file> "<title>"` and a `Closes #<n>` line.
- Merge with `fj pr merge <n> -M squash -t "<title> (#<n>)" -m "<body>"` after `ci / check` and `ci / image` pass.
  The body must end with `Signed-off-by: Ronny Trommer <ronny@no42.org>`.
  fj ignores `.forgejo/default_merge_message/SQUASH_TEMPLATE.md`, and commitlint on `main` fails a squash commit without the trailer.
  `main` is protected: it takes no direct pushes, no merge commits and no merge before both checks pass.

## Gotchas

- `make check-identifiers` fails on IPv4 addresses outside 192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24, 198.18.0.0/15, 10.42.0.0/16 and the link-local 169.254.0.0/16, and on hostnames from `$OLAB_DENYLIST`.
  Use documentation addresses in tests and docs.
- Collections are pinned by commit SHA with the release tag as a trailing comment.
  The nl6 version in every catalog spec must match the `labmonkeys.nl6` pin, and a test checks it.
- Catalog names are `[vm-|compose-]<lab>[-<extra>]`, 20 characters at most.
  No prefix means the spec runs on VMs and on Compose, and `tests/test_catalog.py` checks each prefix and the table in `catalog/README.md`.
- The specs in `tests/fixtures/` are test inputs, not copies of the catalog.
- Proxmox guests name NIC n `ens{18+n}` on q35, with `enp6s*` only as an altname.
  KVM guests name it `enp{n+1}s0`.
- Every new source file starts with the SPDX header `Apache-2.0` and `Copyright <year> Ronny Trommer <ronny@no42.org>`.
- User docs live in `website/docs/` as plain Markdown, with no MDX and no admonitions, so they also render on Forgejo.
  A topic lives in one place: a section that moves there is cut from the README, which links to the page.
  The README holds no user docs: it has the install, links into the site, Development and License.
  The reference has three groups: `commands/`, `configuration/` and `lab-specs/`.
  `tests/test_docs.py` fails when a command option, a config key, a spec field or a kind is missing from them.
  It also enforces the quickstart shape, that every `olab` command in an `sh` block exists in the CLI, and that a page and the README share no prose.
- The site has one page outside the docs: the landing page `website/src/pages/index.js`.
  Its colours come from the `--olab-*` palette in `website/src/css/custom.css`, and the logo in its hero is the only animation on the site.
  `tests/test_site.py` checks the palette contrast, the header entries, the logo drawing, and that every landing page link and `olab` command is real.
- `openspec/` and `docs/superpowers/` are local-only and ignored by git.
  Design documents stay on the machine that wrote them; the repo records decisions in code, docs and PRs.
