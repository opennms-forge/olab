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
- Compose labs are not tested with Docker Desktop, Colima, Rancher Desktop or Podman yet.
  On macOS only OrbStack is tested.
- The OpenNMS 36 and 37 images, for Compose labs and for stacks from the [stack editor](../build-your-own-lab/stack-editor.md), need an x86-64 CPU with AVX2 (x86-64-v3).
  They do not start under Rosetta emulation on Apple silicon, or in a KVM or Proxmox guest with CPU type `kvm64` or `x86-64-v2-AES`.
  They exit at once with `Fatal glibc error: CPU does not support x86-64-v3`.
  `olab check -f <spec> --provider compose` and `olab up` refuse such an engine before they create anything.
  A stack from the editor has no such check.
- For Compose labs, the wrapper on Linux follows `DOCKER_HOST` but not other `docker context` settings, as [The Docker socket](../quickstart/compose.md#the-docker-socket) explains.
- A plain `docker restart` of a routed service in a Compose lab drops its route to nl6.
  [Restart a routed service](../quickstart/compose.md#restart-a-routed-service) says how to restart it.
