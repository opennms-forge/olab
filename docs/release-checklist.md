# Release checklist

Run this by hand before every release.
It creates VMs on real hosts, so it is not part of CI.
Run the whole list once on a Proxmox host and once on a KVM host.
Record each run in the History table at the end.

## Before you start

- [ ] `make check` passes on the release commit.
- [ ] In `ansible/requirements.yml`, the `labmonkeys.nl6` pin points at the nl6 release tag, not the PR commit.
- [ ] In `catalog/first-lab.yml`, the nl6 component version is that nl6 release.
- [ ] `make image-smoke` passes on an `arm64` host.
- [ ] `make image-smoke` passes on an `amd64` host.
- [ ] README "Known limitations" still lists the KVM libvirt SSH host-key limitation.
- [ ] Your config has a section for the provider under test, and `PROXMOX_VE_API_TOKEN` is exported for Proxmox.

## Per provider

Set `P` to `proxmox` or `kvm`.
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
   Install the SNMP tools there first if they are missing (`apt-get install -y snmp`).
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
