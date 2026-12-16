# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Read a vCenter's inventory for the config wizard and the host checks.

`Inventory` is what the checks see. `PyvmomiInventory` implements it over pyvmomi; no pyvmomi
type leaves this module. The password goes to SmartConnect only and never into a message:
errors name the exception type, not its text.
"""

from __future__ import annotations

import http.client
import ssl
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Protocol

TIMEOUT = 10

CERTIFICATE_NOT_TRUSTED = (
    "certificate not trusted, set insecure: true if the host uses a self-signed certificate"
)

# What the vsphere provider (providers/vmware/main.tf) needs to clone, resize and configure
# VMs and create port groups, plus what `olab prepare` (ansible/prepare-vmware.yml) needs to
# create the folder, import the OVA, strip its vApp configuration and mark it a template.
REQUIRED_PRIVILEGES: frozenset[str] = frozenset(
    {
        "Datastore.AllocateSpace",
        "Datastore.Browse",
        "DVPortgroup.Create",
        "DVPortgroup.Delete",
        "DVPortgroup.Modify",
        "Folder.Create",
        "Network.Assign",
        "Resource.AssignVMToPool",
        "vApp.ApplicationConfig",
        "vApp.Import",
        "VirtualMachine.Config.AddNewDisk",
        "VirtualMachine.Config.AddRemoveDevice",
        "VirtualMachine.Config.AdvancedConfig",
        "VirtualMachine.Config.CPUCount",
        "VirtualMachine.Config.DiskExtend",
        "VirtualMachine.Config.EditDevice",
        "VirtualMachine.Config.Memory",
        "VirtualMachine.Config.Settings",
        "VirtualMachine.Interact.PowerOff",
        "VirtualMachine.Interact.PowerOn",
        "VirtualMachine.Inventory.Create",
        "VirtualMachine.Inventory.CreateFromExisting",
        "VirtualMachine.Inventory.Delete",
        "VirtualMachine.Provisioning.Clone",
        "VirtualMachine.Provisioning.DeployTemplate",
        "VirtualMachine.Provisioning.MarkAsTemplate",
    }
)


# What a lab marked `measurement: true` needs on top of REQUIRED_PRIVILEGES: a per-VM DRS
# override writes the cluster's configuration, and a full memory reservation is a VM resource
# change. They are read on the cluster the lab runs in: `Host.Inventory.EditCluster` can only
# be granted on a cluster or above, and a cluster read also reports what propagates from the
# root. A grant made on the VM folder alone is not seen.
MEASUREMENT_PRIVILEGES: frozenset[str] = frozenset(
    {
        "Host.Inventory.EditCluster",
        "VirtualMachine.Config.Resource",
    }
)


class VsphereError(Exception):
    """A vCenter call failed. The message never contains the password."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return self.message


class Inventory(Protocol):
    # A docstring is each method's whole body: a `...` after it is a statement with no effect.

    def datacenters(self) -> list[str]:
        """Names of the datacenters the session can see."""

    def clusters(self, dc: str) -> list[str]:
        """Names of the clusters in the datacenter."""

    def datastores(self, dc: str) -> list[tuple[str, int]]:
        """(name, free GiB) of each datastore of the datacenter."""

    def switches(self, dc: str) -> list[str]:
        """Names of the distributed switches in the datacenter."""

    def portgroups(self, dc: str) -> list[str]:
        """Names of the datacenter's networks, without distributed switch uplink port groups."""

    def folders(self, dc: str) -> list[str]:
        """VM folders, as paths below the datacenter's vm folder."""

    def hosts(self, dc: str, cluster: str) -> list[str]:
        """Names of the ESXi hosts in the cluster."""

    def drs_enabled(self, dc: str, cluster: str) -> bool:
        """Whether DRS is on for the cluster."""

    def host_memory_mib(self, dc: str, cluster: str, host: str) -> int:
        """The memory the ESXi host is built with, in MiB; 0 when the cluster has no such host."""

    def template(self, dc: str, name: str) -> str | None:
        """None when no VM has that name, else "vm" or "template"."""

    def privileges(self, cluster: tuple[str, str] | None = None) -> frozenset[str]:
        """The privilege ids the session holds on `(datacenter, cluster)`, or on the root folder.

        vCenter grants a privilege on an entity and everything below it, so a session can
        hold a privilege on one cluster and not at the root. Ask about the entity you mean.
        """

    def close(self) -> None:
        """End the vCenter session."""


def _type_name(exc: BaseException) -> str:
    # pyvmomi names its classes "vim.fault.InvalidLogin"; the last part reads better.
    return type(exc).__name__.rsplit(".", 1)[-1]


def _is_certificate_error(exc: BaseException | None) -> bool:
    """True when `exc`, its URLError reason or its cause chain is a certificate failure."""
    seen = 0
    while exc is not None and seen < 10:
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        reason = getattr(exc, "reason", None)
        if isinstance(reason, ssl.SSLCertVerificationError):
            return True
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return False


def probe(server: str, insecure: bool) -> str:
    """Fetch the unauthenticated API document of `server` and return its vim25 version."""
    context = ssl.create_default_context()
    if insecure:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    not_vcenter = f"{server} is not a vCenter, the API document is missing"
    try:
        request = urllib.request.Request(f"https://{server}/sdk/vimServiceVersions.xml")
        # The fixed https:// prefix keeps this to an https URL.
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected  # noqa: E501
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=context) as response:
            body = response.read()
    except urllib.error.HTTPError:
        raise VsphereError(not_vcenter) from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            raise VsphereError(CERTIFICATE_NOT_TRUSTED) from None
        raise VsphereError(f"{server} does not answer: {exc.reason}") from None
    except OSError as exc:
        raise VsphereError(f"{server} does not answer: {exc}") from None
    except (ValueError, http.client.InvalidURL):
        raise VsphereError(f"{server} does not answer: not a host name") from None
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise VsphereError(not_vcenter) from None
    for namespace in root.iter("namespace"):
        if namespace.findtext("name") == "urn:vim25":
            version = namespace.findtext("version")
            if version:
                return version.strip()
    raise VsphereError(not_vcenter)


class PyvmomiInventory:
    """Inventory over a pyvmomi service instance."""

    def __init__(self, si: Any) -> None:
        self._si = si
        self._content = si.RetrieveContent()

    @classmethod
    def connect(cls, server: str, user: str, password: str, insecure: bool) -> PyvmomiInventory:
        from pyVim import connect as pyvim
        from pyVmomi import vim

        try:
            # insecure mirrors the config's flag; pyvmomi then skips certificate validation.
            si = pyvim.SmartConnect(
                host=server, user=user, pwd=password, disableSslCertValidation=insecure
            )
            return cls(si)
        except vim.fault.InvalidLogin:
            raise VsphereError("login rejected") from None
        except Exception as exc:
            # SmartConnect also raises HTTPException, ExpatError and a plain Exception for a
            # web server that is not a vCenter. Only the type name is safe to show.
            if _is_certificate_error(exc):
                raise VsphereError(CERTIFICATE_NOT_TRUSTED) from None
            raise VsphereError(f"{server} does not answer: {_type_name(exc)}") from None

    @contextmanager
    def _reading(self, what: str) -> Iterator[None]:
        try:
            yield
        except VsphereError:
            raise
        except Exception as exc:
            # pyvmomi faults, and HTTPException or OSError from a dropped session.
            raise VsphereError(f"{what} not readable: {_type_name(exc)}") from None

    def _view(self, container: Any, kind: Any) -> list[Any]:
        view = self._content.viewManager.CreateContainerView(container, [kind], True)
        try:
            return list(view.view)
        finally:
            view.Destroy()

    def _datacenter(self, dc: str) -> Any:
        from pyVmomi import vim

        for datacenter in self._view(self._content.rootFolder, vim.Datacenter):
            if datacenter.name == dc:
                return datacenter
        raise VsphereError(f"datacenter {dc} not found")

    def _cluster(self, dc: str, cluster: str) -> Any:
        from pyVmomi import vim

        for found in self._view(self._datacenter(dc).hostFolder, vim.ClusterComputeResource):
            if found.name == cluster:
                return found
        raise VsphereError(f"cluster {cluster} not found")

    def datacenters(self) -> list[str]:
        from pyVmomi import vim

        with self._reading("datacenters"):
            return [d.name for d in self._view(self._content.rootFolder, vim.Datacenter)]

    def clusters(self, dc: str) -> list[str]:
        from pyVmomi import vim

        with self._reading("clusters"):
            hosts = self._datacenter(dc).hostFolder
            return [c.name for c in self._view(hosts, vim.ClusterComputeResource)]

    def datastores(self, dc: str) -> list[tuple[str, int]]:
        with self._reading("datastores"):
            # An inaccessible datastore reports no free space.
            return [
                (d.name, (d.summary.freeSpace or 0) // 1024**3)
                for d in self._datacenter(dc).datastore
            ]

    def switches(self, dc: str) -> list[str]:
        from pyVmomi import vim

        with self._reading("switches"):
            networks = self._datacenter(dc).networkFolder
            return [s.name for s in self._view(networks, vim.DistributedVirtualSwitch)]

    def portgroups(self, dc: str) -> list[str]:
        from pyVmomi import vim

        with self._reading("port groups"):
            names = []
            for network in self._datacenter(dc).network:
                # A distributed switch's uplink port group carries no VM traffic.
                if isinstance(network, vim.dvs.DistributedVirtualPortgroup) and getattr(
                    network.config, "uplink", False
                ):
                    continue
                names.append(network.name)
            return names

    def folders(self, dc: str) -> list[str]:
        from pyVmomi import vim

        with self._reading("folders"):
            root = self._datacenter(dc).vmFolder
            paths = []
            for folder in self._view(root, vim.Folder):
                parts = []
                node = folder
                while node is not None and node != root:
                    parts.append(node.name)
                    node = node.parent
                paths.append("/".join(reversed(parts)))
            return paths

    def hosts(self, dc: str, cluster: str) -> list[str]:
        with self._reading("hosts"):
            return [h.name for h in self._cluster(dc, cluster).host]

    def host_memory_mib(self, dc: str, cluster: str, host: str) -> int:
        with self._reading("hosts"):
            for h in self._cluster(dc, cluster).host:
                if h.name == host:
                    return int(h.hardware.memorySize) // (1024 * 1024)
        return 0

    def drs_enabled(self, dc: str, cluster: str) -> bool:
        with self._reading("DRS configuration"):
            return bool(self._cluster(dc, cluster).configurationEx.drsConfig.enabled)

    def template(self, dc: str, name: str) -> str | None:
        from pyVmomi import vim

        with self._reading("templates"):
            for vm in self._view(self._datacenter(dc).vmFolder, vim.VirtualMachine):
                if vm.name == name:
                    return "template" if vm.config is not None and vm.config.template else "vm"
            return None

    def privileges(self, cluster: tuple[str, str] | None = None) -> frozenset[str]:
        with self._reading("privileges"):
            content = self._content
            asked = content.rootFolder if cluster is None else self._cluster(*cluster)
            user = content.sessionManager.currentSession.userName
            granted = content.authorizationManager.FetchUserPrivilegeOnEntities(
                entities=[asked], userName=user
            )
            return frozenset(
                p.privId for entity in granted for p in entity.privAvailability if p.isGranted
            )

    def close(self) -> None:
        from pyVim import connect as pyvim

        pyvim.Disconnect(self._si)


connect_factory: Callable[[str, str, str, bool], Inventory] = PyvmomiInventory.connect


def connect(server: str, user: str, password: str, insecure: bool) -> Inventory:
    """Log in to `server` and return its inventory. Raises VsphereError."""
    return connect_factory(server, user, password, insecure)
