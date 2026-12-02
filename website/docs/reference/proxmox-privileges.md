---
sidebar_position: 5
---

# Proxmox VE privileges

olab manages VMs through an API token.
The token needs these privileges on path `/`:

- `VM.Allocate`
- `VM.Clone`
- `VM.Config.CDROM`
- `VM.Config.CPU`
- `VM.Config.Cloudinit`
- `VM.Config.Disk`
- `VM.Config.HWType`
- `VM.Config.Memory`
- `VM.Config.Network`
- `VM.Config.Options`
- `VM.Audit`
- `VM.GuestAgent.Audit`
- `VM.PowerMgmt`
- `Datastore.Allocate`
- `Datastore.AllocateSpace`
- `Datastore.AllocateTemplate`
- `Datastore.Audit`
- `SDN.Use`
- `Sys.Audit`

Proxmox VE 9 removed `VM.Monitor`.
`VM.GuestAgent.Audit` replaces it for the guest-agent reads that tell olab each VM's addresses.
On Proxmox VE 8, grant this in place of `VM.GuestAgent.Audit`:

- `VM.Monitor`

## Create the token

1. Add the user `olab` in the realm `pve`.
2. Create a role `olab` with the privileges above.
3. Grant the role to `olab@pve` on path `/`.
4. Add an API token for `olab@pve` with the token ID `olab` and **Privilege Separation** off.

With privilege separation off, the token has the privileges of its user.
Proxmox VE shows the secret once.
The token is `olab@pve!olab=` followed by that secret.
Export it under the name the config has in `api_token_env`:

```sh
export PROXMOX_VE_API_TOKEN='olab@pve!olab=00000000-0000-0000-0000-000000000000'
```

`olab check` names a privilege the token lacks.
