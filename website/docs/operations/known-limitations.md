---
sidebar_position: 3
---

# Known limitations

- On vSphere, `olab prepare` has not completed against a real vCenter.
  It uploads the OVA disk straight to an ESXi host, so the controller must reach the hosts on TCP 443, not only vCenter.
  An existing Ubuntu 26.04 cloud-init template without vApp configuration works in its place.
- On KVM, olab does not verify the hypervisor's SSH host key for the libvirt connection.
  The libvirt provider only supports `known_hosts_verify=ignore`.
- Passphrase-protected SSH keys do not work, because the container has no ssh-agent.
- Nodes install the QEMU guest agent through cloud-init at first boot, so the first boot needs internet access and takes a few minutes longer.
- The wrapper always uses `~/.config/olab` and `~/.local/share/olab`.
  It ignores `OLAB_CONFIG` and `OLAB_STATE_DIR` set on the host.
- `ssh_private_key` and `ssh_public_key` must be absolute paths or start with `~/`.
- A VM larger than one NUMA node cannot be pinned.
  olab refuses it instead of splitting it.
- A config saved by the [setup wizard](../reference/commands/web.md#the-setup-wizard) loses its comments, because the wizard rewrites the file.
  The diff before Save shows it, and the backup keeps the old text.
