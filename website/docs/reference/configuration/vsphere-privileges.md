---
sidebar_position: 6
---

# vSphere privileges

olab logs in to vCenter as a user with a password.
The user needs these privileges on the vCenter root object:

- `Datastore.AllocateSpace`
- `Datastore.Browse`
- `DVPortgroup.Create`
- `DVPortgroup.Delete`
- `DVPortgroup.Modify`
- `Folder.Create`
- `Network.Assign`
- `Resource.AssignVMToPool`
- `vApp.ApplicationConfig`
- `vApp.Import`
- `VirtualMachine.Config.AddNewDisk`
- `VirtualMachine.Config.AddRemoveDevice`
- `VirtualMachine.Config.AdvancedConfig`
- `VirtualMachine.Config.CPUCount`
- `VirtualMachine.Config.DiskExtend`
- `VirtualMachine.Config.EditDevice`
- `VirtualMachine.Config.Memory`
- `VirtualMachine.Config.Settings`
- `VirtualMachine.Interact.PowerOff`
- `VirtualMachine.Interact.PowerOn`
- `VirtualMachine.Inventory.Create`
- `VirtualMachine.Inventory.CreateFromExisting`
- `VirtualMachine.Inventory.Delete`
- `VirtualMachine.Provisioning.Clone`
- `VirtualMachine.Provisioning.DeployTemplate`
- `VirtualMachine.Provisioning.MarkAsTemplate`

## For a measurement lab

A lab with [`measurement: true`](../lab-specs/index.md#measurement-labs) needs two more:

- `Host.Inventory.EditCluster`, to write the per-VM DRS override that stops DRS moving the lab.
- `VirtualMachine.Config.Resource`, to reserve the VMs' memory.

olab reads both on the cluster the lab runs in, rather than on the root folder.
vCenter reports the privileges granted on the cluster itself as well as those propagating from above, so a grant on the cluster and a global grant both work.

Grant them together, as one role.
`Host.Inventory.EditCluster` can only come from the cluster or above, so a measurement lab needs a cluster-scoped grant in any case.
olab does not look at the VM folder, so `VirtualMachine.Config.Resource` granted there alone is refused even though vCenter would accept it. Grant it on the cluster with the other one.

Without them `olab up` refuses a measurement lab and names what is missing; an ordinary lab is unaffected.
[`olab check -f <spec>`](../commands/check.md) asks the same question without creating anything.

## Create the user

1. Add the user `olab` in the `vsphere.local` domain.
2. Create a role `olab` with the privileges above.
3. Grant the role to `olab@vsphere.local` as a global permission, or on the vCenter Server object, with **Propagate to children** on.

Export the password under the name the config has in `password_env`:

```sh
export VSPHERE_PASSWORD='the password'
```

The Password step of the [setup wizard](../commands/web.md#vsphere) names a privilege the user lacks.
