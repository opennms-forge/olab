# Contributing to olab

## Start from an issue

Open an issue before you open a pull request.
Use the bug or enhancement form.
The forms ask for the facts a reviewer needs.
A blank issue, for example one filed with `fj issue create`, follows the same sections as the form.
Reference the issue in the pull request with `Closes #<number>`.

## Make the change

Install [mise](https://mise.run), then run `make setup` once; it installs the pinned tools and the locked Python environment.
Run `make help` for the development targets.
A new component kind follows the steps in [Add a component kind](website/docs/build-your-own-lab/add-a-kind.md).
Run `make check` before you push.
CI runs it together with `make image-smoke`, and a pull request needs both green.
`main` takes no direct pushes.
Pull requests merge as one squashed commit once both checks pass.

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/): `<type>[scope]: <description>`, for example `fix(kvm): use an absolute backing path`.

## Developer Certificate of Origin

Sign off every commit with `git commit -s`.
The sign-off certifies the [DCO](https://developercertificate.org/).
The `Signed-off-by` trailer names a human, the person responsible for the contribution.
Commits authored by Renovate need no sign-off, because a bot cannot certify the DCO.

## AI-assisted contributions

AI assistance is welcome.
A commit made with an AI agent also carries an `Assisted-by: <Agent>:<model>` trailer, for example `Assisted-by: ClaudeCode:claude-opus-5-5`.
The human who signs off reviews all AI-generated code and is responsible for its correctness and license compliance.
Agents find project instructions in `AGENTS.md`.

## Security

Do not report vulnerabilities in a public issue.
See `SECURITY.md`.
