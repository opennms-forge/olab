# Release checklist

Run this by hand before every release.
It creates VMs on real hosts, so it is not part of CI.
Run the whole list once per provider: a Proxmox host, a KVM host and, once access exists, a vCenter.
Record each run in the History table at the end.

## Before you start

- [ ] `make check` passes on the release commit.
- [ ] In `ansible/requirements.yml`, the `labmonkeys.nl6` pin is the commit SHA of an nl6 release tag, with the tag in the trailing comment.
- [ ] In `catalog/core-single.yml`, the nl6 component version is that nl6 release.
- [ ] `website/docs/operations/known-limitations.md` still lists the KVM libvirt SSH host-key limitation.
- [ ] Your config has a section for the provider under test, `PROXMOX_VE_API_TOKEN` is exported for Proxmox, and `VSPHERE_PASSWORD` for vSphere.
- [ ] `jq` is installed on the controller, for step 6.

## Per provider

Set `P` to `proxmox`, `kvm` or `vmware`.
Deployment names are global across providers.
When a lab from another provider still exists, copy the catalog spec to a scratch file with a different `name:` first.
On vSphere, step 3 also confirms the clone boots with the VMware datasource: `cloud-id` on a guest reports `vmware`, and `ip link` shows `ens160`, `ens192` and `ens224`.
Run every step with `--provider $P` if it is not your default.

1. [ ] Prepare the host.
   ```
   olab prepare --provider $P
   ```
2. [ ] Write the config with the wizard.
   Move your `config.yml` out of `~/.config/olab` so the directory holds no config, and unset the secret variable (`PROXMOX_VE_API_TOKEN` or `VSPHERE_PASSWORD`).
   Run `olab web` from the wrapper.
   ```
   mv ~/.config/olab/config.yml ~/olab-config.yml.keep
   unset PROXMOX_VE_API_TOKEN VSPHERE_PASSWORD
   olab web
   ```
   Open the `/setup` URL it prints, `http://127.0.0.1:8480/setup`.

   On Proxmox, complete the seven steps against the host, pasting the token in the API token step.
   Every check must be green.
   Save.
   In a second shell, run the `export` line and `olab prepare` that the page prints.
   `olab prepare` reports the template from step 1 as existing.
   Press Check template and confirm it saves the template id.

   On KVM, choose KVM in the Host step and complete the six steps against the host: Host, SSH access, Pool, Networks, Image and Save.
   In the Networks step, pick the host bridge `br0`, or a new libvirt network `olab-mgmt` to test the NAT path.
   Every check must be green, except up to two warnings that `olab prepare` clears: a libvirt network that does not exist yet, and a base image not in the pool yet.
   Step 1 has usually run `olab prepare` already, so these warnings rarely show.
   Save.
   In a second shell, run `olab prepare --provider kvm` as the page prints it.
   Press Check image and confirm it reports the base image in the pool.

   On vSphere, choose vSphere in the Host step and complete the seven steps against vCenter: Host, Password, SSH access, Placement, Networks, Template and Save.
   Paste the password in the Password step.
   Every check must be green, except up to two warnings that `olab prepare` clears: a VM folder that does not exist yet, and a template not deployed yet.
   Step 1 has usually run `olab prepare` already, so these warnings rarely show.
   Save.
   In a second shell, run the `export` line for `VSPHERE_PASSWORD` and `olab prepare --provider vmware` as the page prints them.
   Press Check template and confirm it saves the template name.
   The next step runs `olab up -f catalog/core-single.yml --provider vmware` with this config.

   Stop `olab web`.
   Keep the written config and the second shell for the rest of the run.
   ```
   olab check --provider $P
   ```
   `olab check` prints `ok` on every line and exits 0.
   The next step's `olab up` runs with this config.
   Put your own config back after the run.
3. [ ] Bring up the first lab.
   ```
   olab up -f catalog/core-single.yml --provider $P
   ```
4. [ ] Three components are listed: database, core and nl6.
   ```
   olab endpoints core-single
   ```
5. [ ] Create 5 devices through the nl6 API, then poll one from core.
   Take the nl6 and core mgmt addresses from `olab endpoints core-single`.
   Run the curl from a host that reaches the nl6 mgmt address, for example over the jump host.
   The devices start at `10.42.0.1`.
   ```
   ssh -J <jump_host> <user>@<nl6 mgmt address> \
     "curl -fsS -X POST http://<nl6 mgmt address>:8080/api/v1/devices -H 'Content-Type: application/json' -d '{\"start_ip\":\"10.42.0.1\",\"device_count\":5,\"netmask\":\"16\"}'"
   ```
   Then run `snmpget` on the core VM.
   Install the SNMP tools there first if they are missing (`sudo NEEDRESTART_SUSPEND=1 apt-get install -y snmp`).
   Without `NEEDRESTART_SUSPEND=1`, needrestart restarts OpenNMS after the install, and step 6 fails for several minutes.
   The nl6 default community is `public`.
   ```
   ssh -J <jump_host> <user>@<core mgmt address> snmpget -v2c -c public 10.42.0.1 1.3.6.1.2.1.1.1.0
   ```
6. [ ] The OpenNMS URL a user gets answers with 200.
   `core-single` has no gateway or monitoring VM, so OpenNMS answers on the Core's mgmt address over HTTPS with a self-signed certificate.
   Set `NAME` to the lab's name, `core-single` or your renamed copy.
   The `olab up` summary prints the URL under the Core line, and the endpoints record it on the `opennms-core` component.
   ```
   NAME=core-single
   URL=$(olab endpoints $NAME | jq -r '.components[] | select(.kind == "opennms-core") | .urls.opennms')
   echo "$URL"
   curl -fsSk -o /dev/null -w '%{http_code}\n' "${URL:?}login.jsp"
   ```
   Run the curl from a controller on the provider's mgmt subnet.
   From anywhere else, run it on the jump host, which needs curl and a route to mgmt.
   ```
   ssh <jump_host> "curl -fsSk -o /dev/null -w '%{http_code}\n' ${URL:?}login.jsp"
   ```
   Then run `olab web $NAME` and open the URL it prints.
   On a controller without a browser, forward the port as in gateway step 6.
   The Applications table has one row, OpenNMS, with `$URL` and login `admin`.
   In a browser that reaches the mgmt subnet, Open loads the OpenNMS login page once the browser accepts the certificate.
7. [ ] On Proxmox and KVM only, VMs are pinned to a NUMA node.
   Add a `numa` list to the provider config first, then bring up a fresh `core-single`.
   `olab up` prints a `numa node` line per VM.
   On the host, run these for each VM's QEMU pid.
   `numastat` shows at least 95% of the memory on the printed node.
   `taskset` shows the printed cpuset.
   ```
   numastat -p <pid>
   taskset -pc <pid>
   ```
   On Proxmox the pid is in `/var/run/qemu-server/<vmid>.pid`, and `qm config` shows no `affinity`: olab pins from the host, not through the VM config.
8. [ ] A second deployment comes up beside the first with disjoint addresses.
   The name comes from the spec, so copy the catalog file to a scratch file below the current directory and rename it.
   ```
   mkdir -p scratch
   sed 's/^name: core-single$/name: core-single-b/' catalog/core-single.yml > scratch/core-single-b.yml
   olab up -f scratch/core-single-b.yml --provider $P
   olab endpoints core-single-b
   ```
   Compare mgmt and internal addresses, VM ids and VLANs of both deployments with `olab show core-single` and `olab show core-single-b`.
   The raw values are in `allocation.json` under `~/.local/share/olab/deployments/<name>/`.
9. [ ] Tear down both and check nothing is left.
   ```
   olab down core-single
   olab down core-single-b
   ```
   No VMs, volumes, networks or VLANs from either deployment remain on the host.

## Gateway lab

Run this once per provider, after the steps above.
Run it from a controller on the provider's mgmt subnet.
That is the case that broke 0.6.0, where the controller reached the outside address through the router and the replies came back directly over mgmt.
Set `P` as above and set the provider's `outside` in your config.
Use a copy of the spec with a different `name:` when `core-kafka-gateway` already exists.

1. [ ] Bring up the gateway variant of `core-kafka-monitor`.
   ```
   olab up -f catalog/core-kafka-gateway.yml --provider $P
   ```
   `olab up` applies the gateway first and prints its outside address and one URL per line.
2. [ ] Leave the lab idle for more than 100 s, then run `olab up` again.
   The second run must finish.
   This catches a router that drops idle connections.
3. [ ] Every lab VM reaches the internet through the gateway.
   Take the addresses from `olab endpoints core-kafka-gateway` and run this on each VM through the gateway.
   ```
   ssh -J olab@<gateway outside address> <user>@<mgmt address> "curl -fsS -o /dev/null -w '%{http_code}\n' https://example.com"
   ```
4. [ ] Every URL printed by `olab up` answers through the gateway, including the Grafana, Prometheus, Pyroscope, Kafka and pgAdmin paths that go on to the monitor.
   ```
   curl -fsSk -o /dev/null -w '%{http_code}\n' <url>
   ```
5. [ ] Nothing on the LAN reaches a lab VM's mgmt address.
   Run this from the controller and from another host on the LAN.
   Both must time out.
   ```
   ping -c 3 -W 2 <mgmt address>
   ```
6. [ ] `olab web core-kafka-gateway` shows the gateway lab as recorded.
   Open the URL it prints, `http://127.0.0.1:8480/#core-kafka-gateway`.
   The wrapper listens on 127.0.0.1 only, so on a controller without a browser forward the port with `ssh -L 8480:127.0.0.1:8480 <controller>`.
   Do not set `OLAB_WEB_BIND` for this, because the page serves the lab's passwords.
   Check each item:
   - [ ] The mgmt bar shows the lab's own mgmt network from `olab show core-kafka-gateway`, not the provider's mgmt subnet.
   - [ ] Clicking the gateway card shows `ssh olab@<gateway outside address>`, with no `-J`.
   - [ ] An outside bar above mgmt joins the gateway at its outside address and is labelled with the provider's `outside` bridge, network or port group.
   - [ ] A dashed box labelled External Access frames the outside bar.
   - [ ] A dashed box labelled Isolated Lab frames the VMs, the internal networks and mgmt.
   - [ ] The line under the Applications heading reads "Through the gateway at <gateway outside address>", and every URL in the table uses that address.
   - [ ] The table has one row for each URL `olab up` printed, in the order OpenNMS, Grafana, Prometheus, Pyroscope, nl6, Kafka UI, pgAdmin.
   - [ ] OpenNMS shows login `admin`, Grafana `admin` and pgAdmin `admin@olab.lab`; every other row says no login.
   - [ ] A password shows as dots. Show reveals it and turns into Hide; Grafana and pgAdmin never show "unavailable".
   - [ ] Copy puts the password on the clipboard and reads Copied.
   - [ ] Open starts the app in a new tab.
7. [ ] Tear it down and check nothing is left.
   ```
   olab down core-kafka-gateway
   ```
   No VMs, volumes, networks or VLANs remain, including the isolated mgmt network.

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
| 2026-10-25 | 0.2.0-rc1 (released image) | proxmox | pass | Steps 1-7 with the signed rc1 image, the first that runs as the calling user (#66). `up` and `down` as the calling user left no VMs, disks or configs on the host. |
| 2026-10-25 | 0.2.0-rc1 (released image) | kvm | fail | Step 2 failed in Tofu: the libvirt provider is a static Go binary that ignores nss_wrapper and needs `USER` for a UID without a passwd entry. Fixed in #69 (#68). `down` with the fixed image cleaned up the partial deployment. |
| 2026-10-25 | 0.2.0-rc2 (released image) | proxmox | fail | Steps 1-4, 6 and 7 passed. Step 5 failed twice: the core role's `Restart opennms` handler runs after its readiness wait, and the stop runs into both systemd timeouts, so `up` returned while Core was down. Fixed in #72 (#71), upstream opennms-forge/ansible-opennms#223. |
| 2026-10-25 | 0.2.0-rc3 (released image) | proxmox | pass | Steps 1-7 with the signed rc3 image. Step 5 ran right after `up` and returned 200. |
| 2026-10-25 | 0.2.0-rc3 (released image) | kvm | pass | Steps 1-7 with the signed rc3 image. Step 5 right after `up` returned 200. The two labs got separate libvirt networks; teardown left no domains, networks or volumes. |
| 2026-10-26 | 0.2.1-rc1 (released image) | proxmox | pass | Steps 1-7 with the signed rc1 image and the renamed `core-single` spec. Step 6 passed on retry: unattended-upgrades on the fresh core VM upgraded openssh-server and systemd mid-playbook, which dropped Ansible's connection (#79). Teardown left no VMs, configs or disks. |
| 2026-10-26 | 0.2.1-rc1 (released image) | kvm | pass | Steps 1-7 with the signed rc1 image. Step 2 passed on retry: the controller laptop slept on battery and dropped the SSH connection; later steps ran under `caffeinate -i`. The two labs got separate libvirt networks; teardown left no domains, networks or volumes. |
| 2026-10-26 | 0.2.1-rc2 (released image) | proxmox | pass | Steps 1-7 with the signed rc2 image, which turns off apt's periodic jobs on guests (#79). No retries. Teardown left no VMs, configs or disks. |
| 2026-10-26 | 0.2.1-rc2 (released image) | kvm | pass | Steps 1-7 with the signed rc2 image. No retries. The two labs got separate libvirt networks; teardown left no domains, networks or volumes. |
| 2026-10-30 | 0.2.1-24-g7776ebd (main, local image) | proxmox | pass | Steps 1-7 with `core-minion-kafka` as the first lab (#114) and `core-single` as the second. Step 5 returned 200 right after `up` with the Core wait removed from site.yml (#115, #87). Kafka advertised its `msgbus` address, the Minion registered in location `minion` with status up, and step 4's snmpget ran from the Minion; the Core has no path to the simulated network. Teardown left no VMs, disks, snippets or VLAN interfaces. |
| 2026-10-30 | 0.2.1-24-g7776ebd (main, local image) | kvm | pass | Steps 1-7 with `core-minion-kafka` (renamed copy) as the first lab and `core-single` as the second, in parallel with the Proxmox run. Same checks as on Proxmox; each deployment got its own libvirt networks (`olab-<name>-db`, `-msgbus`, `-sim`). Teardown left no domains, networks or olab volumes. |
| 2026-11-01 | 0.4.0-2-g8ef8aca (PR #118 head, local image) | proxmox | pass | Steps 1-7 with `core-single` on nl6 0.38.1 (#118). Step 5 returned 200 right after `up`. Step 4 created 5 devices and snmpget answered from the core. Teardown left no VMs, disks, snippets or VLAN interfaces. |
| 2026-11-01 | 0.4.0-2-g8ef8aca (PR #118 head, local image) | kvm | pass | Steps 1-7 with `core-single` on nl6 0.38.1, in parallel with the Proxmox run. 0.38.1's `start_ip` validation answered 400 to an IPv6 address. Teardown left no domains, networks or volumes. |
| 2026-11-02 | 0.5.0 (main 7592b49) | proxmox | pass | Steps 1-7 with a custom `internal.cidr` (#129). Both labs got the first two /24s of the block on separate VLANs, and the guests carried those addresses. Core polled nl6 over the sim route and the web UI answered 200. `olab up` with a block overlapping mgmt was refused before anything was created. |
| 2026-11-02 | 0.5.0 (main 7592b49) | kvm | pass | Steps 1-7 with the default internal block. |
| 2026-11-05 | 0.7.0 (main 119579c, local image) | proxmox | pass | Steps 1-7 and gateway steps 1-7 from a controller on the mgmt subnet. The two `core-single` labs were disjoint in mgmt, VM ids and VLANs. The gateway took its outside address on `vmbr0` by DHCP, and the lab got its own mgmt /24 and VLAN from `internal.cidr`. A second `up` after 120 s idle finished. Every VM reached the internet through the gateway, all seven URLs answered, and the OpenNMS page carried an https base (#152). mgmt addresses timed out from the controller and from another LAN host. Teardown left no VMs, snippets or VLANs. The local image was used because `preview` failed on a GitHub 504 (#166). |
| 2026-11-05 | 0.7.0 (main 119579c, local image) | kvm | pass | Steps 1-7 and gateway steps 1-7, in parallel with the Proxmox run. Each `core-single` lab got its own libvirt networks. The gateway took its outside address on `br0` by DHCP, and the lab got the isolated mgmt network 198.18.0.0/24. Gateway steps 2-5 passed as on Proxmox. Teardown left no domains, networks or volumes, including the isolated mgmt network. |
| 2026-11-06 | 0.7.0 (main 7beda05, local image) | kvm | pass | Gateway steps 1, 4 and 7 with ansible-opennms v0.16.0 and nl6 0.40.0, plus the Core HTTPS checks. `/opennms` through the gateway returned 200 with an https base; Core listened on 8443 and on 8980 only on loopback; the monitor got 200 from `rest/info` on 8443 and was refused on 8980; the three Grafana OpenNMS data sources answered through Grafana's proxy; all seven URLs answered. The first `up` failed at the Kafka download because archive.apache.org was unreachable from the whole site for a few minutes; the second `up` finished. A third `up` moved nl6 from 0.39.0 to 0.40.0 and changed nothing else. Teardown left no domains, networks or volumes. Proxmox was not rerun after 119579c. |
| 2026-11-06 | 0.7.0 (released image) | kvm | pass | Steps 2, 5 and 7 for #190, the first `core-single` run since the Core moved to HTTPS on 8443 (#180). The URL built from `olab endpoints`, `https://<core mgmt>:8443/opennms/`, returned 200 for `login.jsp` from the controller on the mgmt subnet and from the jump host. `olab web` listed one OpenNMS row with that URL and login `admin`. Teardown left no domains, networks or volumes. |
| 2026-11-06 | 0.7.0 (released image) | proxmox | pass | Steps 2, 5 and 7 for #190 with `core-single` renamed `core-single-pve`, in parallel with the kvm run. Same results as on kvm. Teardown left no VMs. |
| 2026-11-07 | 0.7.0-21-g1a0ee72 (main, checkout) | proxmox | pass | Steps 2, 6 and 8 for #215 with `core-single` on a two-node host, the first run of step 6. The guest `numa` block was accepted with the API token. After `up`, every QEMU thread of each VM sat on the printed cpuset, `numastat` showed at least 98% of each VM's memory on the printed node, and `qm config` showed no `affinity`. Two re-runs of `up` after Ansible failures on the controller resumed the lab and pinned again. Teardown left no VMs. |
| 2026-12-01 | 0.9.1-1-g98354ff (PR #284 head, local image) | vmware | partial | First run against a real vCenter (8.0.3), for #120. Steps 1 and 7 only, with a gateway lab like `core-single` and no jump host. `olab prepare` failed at the OVA upload with `urlopen error timed out`, so the lab used an existing Ubuntu 26.04 cloud-init template without vApp configuration; prepare's vApp strip did not run. Clones booted with the VMware datasource (`cloud-id` reported `vmware`) and took their guestinfo network config. The template's PVSCSI controller holds PCI slot 160, so without #284 the NICs came up one name off and the gateway NAT failed; with #284 the gateway showed `ens160` and `ens192` and every node reached the apt archive. DRS placed the VMs when `host` was unset. Core installed Horizon 36.0.6 (#286); `/opennms/` and `/nl6/` answered 200 through the gateway. Two ESXi hosts without NTP made a clone fail the time sync check; pinning `host` worked around it. |
