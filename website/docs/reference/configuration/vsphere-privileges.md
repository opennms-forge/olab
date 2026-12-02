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

## Create the user

1. Add the user `olab` in the `vsphere.local` domain.
2. Create a role `olab` with the privileges above.
3. Grant the role to `olab@vsphere.local` as a global permission, or on the vCenter Server object, with **Propagate to children** on.

Export the password under the name the config has in `password_env`:

```sh
export VSPHERE_PASSWORD='the password'
```

The Password step of the [setup wizard](../commands/web.md#vsphere) names a privilege the user lacks.
