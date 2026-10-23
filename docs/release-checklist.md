# Release checklist

Run this by hand before every release.
It creates VMs on real hosts, so it is not part of CI.
Run the whole list once on a Proxmox host and once on a KVM host.
Record each run in the History table at the end.

## Before you start

- [ ] `make check` passes on the release commit.
- [ ] In `ansible/requirements.yml`, the `labmonkeys.nl6` pin is the commit SHA of an nl6 release tag, with the tag in the trailing comment.
- [ ] In `catalog/first-lab.yml`, the nl6 component version is that nl6 release.
- [ ] README "Known limitations" still lists the KVM libvirt SSH host-key limitation.
- [ ] Your config has a section for the provider under test, and `PROXMOX_VE_API_TOKEN` is exported for Proxmox.

## Per provider

Set `P` to `proxmox` or `kvm`.
Deployment names are global across providers.
When a lab from the other provider still exists, copy the catalog spec to a scratch file with a different `name:` first.
Run every step with `--provider $P` if it is not your default.

1. [ ] Prepare the host.
   ```
   olab prepare --provider $P
   ```
2. [ ] Bring up the first lab.
   ```
   olab up -f catalog/first-lab.yml --provider $P
   ```
3. [ ] Three components are listed: database, core and nl6.
   ```
   olab endpoints first-lab
   ```
4. [ ] Create 5 devices through the nl6 API, then poll one from core.
   Take the nl6 and core mgmt addresses from `olab endpoints first-lab`.
   Run the curl from a host that reaches the nl6 mgmt address, for example over the jump host.
   The devices start at `10.42.0.1`.
   ```
   ssh -J <jump_host> <user>@<nl6 mgmt address> \
     "curl -fsS -X POST http://<nl6 mgmt address>:8080/api/v1/devices -H 'Content-Type: application/json' -d '{\"start_ip\":\"10.42.0.1\",\"device_count\":5,\"netmask\":\"16\"}'"
   ```
   Then run `snmpget` on the core VM.
   Install the SNMP tools there first if they are missing (`sudo NEEDRESTART_SUSPEND=1 apt-get install -y snmp`).
   Without `NEEDRESTART_SUSPEND=1`, needrestart restarts OpenNMS after the install, and step 5 fails for several minutes.
   The nl6 default community is `public`.
   ```
   ssh -J <jump_host> <user>@<core mgmt address> snmpget -v2c -c public 10.42.0.1 1.3.6.1.2.1.1.1.0
   ```
5. [ ] The Core web UI answers on port 8980.
   The VM sits behind the jump host, so run the curl over ssh.
   ```
   ssh -J <jump_host> <user>@<core mgmt address> \
     "curl -fsS -o /dev/null -w '%{http_code}\n' http://localhost:8980/opennms/login.jsp"
   ```
6. [ ] A second deployment comes up beside the first with disjoint addresses.
   The name comes from the spec, so copy the catalog file to a scratch file below the current directory and rename it.
   ```
   mkdir -p scratch
   sed 's/^name: first-lab$/name: first-lab-b/' catalog/first-lab.yml > scratch/first-lab-b.yml
   olab up -f scratch/first-lab-b.yml --provider $P
   olab endpoints first-lab-b
   ```
   Compare mgmt and internal addresses, VM ids and VLANs of both deployments with `olab show first-lab` and `olab show first-lab-b`.
   The raw values are in `allocation.json` under `~/.local/share/olab/deployments/<name>/`.
7. [ ] Tear down both and check nothing is left.
   ```
   olab down first-lab
   olab down first-lab-b
   ```
   No VMs, volumes, networks or VLANs from either deployment remain on the host.

## History

| Date | olab version | Provider | Result | Notes |
|------|--------------|----------|--------|-------|
| 2026-10-21 | 0.1.0.dev0 (PR #1 head) | proxmox | pass | Steps 1-7 on a Proxmox VE 9.2.2 host. Template built by prepare; prepare is idempotent. Core polled 5 nl6 devices over the sim route; web UI 200. Two labs disjoint in mgmt, VM ids and VLANs; teardown left nothing. |
| 2026-10-21 | 0.1.0.dev0 (PR #2 head) | kvm | pass | Steps 1-7 on a libvirt host with a bridged mgmt network. The first attempts found two bugs fixed in PR #2: relative backing path rejected by the provider, and the NIC rename at boot racing with the interface. `down` after the failed `up` cleaned up completely. |
| 2026-10-21 | 0.1.0.dev0 (PR #7 head) | proxmox | pass | Steps 1-7 with q35 VMs and nl6 0.37.0 from the `labmonkeys.nl6` v0.37.0 collection. An earlier attempt with `enp6s*` NIC names failed in the nl6 interface assert; on q35 Proxmox still names NICs `ens18` and up. |
| 2026-10-22 | 0.1.0.dev0 (main 4b20e37) | kvm | pass | Steps 1-7 with nl6 0.37.0. Step 5 passed on retry: installing `snmp` in step 4 let needrestart restart OpenNMS, whose stop runs into the systemd timeout (3 min, then SIGKILL). Step 4 now suspends needrestart. |
| 2026-10-23 | 0.1.1-rc1 (released image) | proxmox | fail | Step 2 failed at the Core task that clears the Liquibase lock: ansible-opennms 0.12.0 passes `db:` to `postgresql_query`, which community.postgresql 5.0.0 removed. Fixed by pinning community.postgresql 4.2.0 (#51, #52) and upstream in opennms-forge/ansible-opennms#210. `down` after the failed `up` cleaned up completely. |
| 2026-10-23 | 0.1.1-rc2 (released image) | proxmox | pass | Steps 1-7 with the signed rc2 image: Python 3.14, ansible-opennms 0.12.0, community.postgresql 4.2.0, OpenTofu 1.13.2, q35 VMs. Step 4 installed snmp with needrestart suspended; OpenNMS was not restarted. |
| 2026-10-23 | 0.1.1-rc2 (released image) | kvm | pass | Steps 1-7 with the signed rc2 image. The two labs ran on separate libvirt networks; teardown left no domains, networks, volumes or bridges. |
