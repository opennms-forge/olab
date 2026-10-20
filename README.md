# olab

olab is a containerized Python CLI that brings OpenNMS labs up on Proxmox and KVM.
It is under construction.
See `docs/design.md` for the design and `docs/plans/2026-10-20-olab.md` for the plan.

Run `make help` for the development targets.

`make check-identifiers` rejects lab hostnames matching the regexes in `$OLAB_DENYLIST`, one per line.
Set `OLAB_DENYLIST` as a repository secret for CI and keep the patterns in `~/.config/olab/denylist` locally.
Never commit the patterns.
