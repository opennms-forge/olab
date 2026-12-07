# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""The vSphere inventory: the API document probe, the pyvmomi client and the fake."""

import http.client
import ssl
import urllib.error
from types import SimpleNamespace

import pytest
from pyVim import connect as pyvim
from pyVmomi import vim

from olab import vsphere_host
from olab.vsphere_host import REQUIRED_PRIVILEGES, PyvmomiInventory, VsphereError
from tests.helpers import EXAMPLE_INVENTORY, FakeInventory

SERVER = "vcenter.example.net"
USER = "olab@vsphere.local"
PASSWORD = "olab-test-password-7c2e"

VERSIONS_XML = b"""<?xml version="1.0" encoding="UTF-8" ?>
<namespaces version="1.0">
 <namespace>
  <name>urn:vim25</name>
  <version>8.0.3</version>
  <priorVersions><version>8.0.2</version></priorVersions>
 </namespace>
</namespaces>
"""


class _Response:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self) -> bytes:
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _urlopen(answer):
    calls = []

    def urlopen(request, timeout, context):
        calls.append((request.full_url, timeout, context))
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    return urlopen, calls


def test_probe_returns_version(monkeypatch):
    urlopen, calls = _urlopen(VERSIONS_XML)
    monkeypatch.setattr(vsphere_host.urllib.request, "urlopen", urlopen)
    assert vsphere_host.probe(SERVER, insecure=True) == "8.0.3"
    url, timeout, context = calls[0]
    assert url == f"https://{SERVER}/sdk/vimServiceVersions.xml"
    assert timeout == 10
    assert context.verify_mode == ssl.CERT_NONE and not context.check_hostname


def test_probe_certificate_error(monkeypatch):
    error = urllib.error.URLError(ssl.SSLCertVerificationError("self-signed certificate"))
    monkeypatch.setattr(vsphere_host.urllib.request, "urlopen", _urlopen(error)[0])
    with pytest.raises(VsphereError) as exc:
        vsphere_host.probe(SERVER, insecure=False)
    assert str(exc.value).startswith("certificate not trusted, set insecure: true")


def test_probe_does_not_answer(monkeypatch):
    error = urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
    monkeypatch.setattr(vsphere_host.urllib.request, "urlopen", _urlopen(error)[0])
    with pytest.raises(VsphereError, match=f"^{SERVER} does not answer: "):
        vsphere_host.probe(SERVER, insecure=False)


@pytest.mark.parametrize(
    "answer",
    [
        urllib.error.HTTPError("u", 404, "Not Found", {}, None),  # type: ignore[arg-type]
        b"<html><body>a web server</body></html>",
        b"not xml at all",
    ],
)
def test_probe_not_vcenter(monkeypatch, answer):
    monkeypatch.setattr(vsphere_host.urllib.request, "urlopen", _urlopen(answer)[0])
    with pytest.raises(VsphereError) as exc:
        vsphere_host.probe(SERVER, insecure=False)
    assert str(exc.value) == f"{SERVER} is not a vCenter, the API document is missing"


def _smart_connect(monkeypatch, outcome):
    calls = []

    def smart_connect(**kwargs):
        calls.append(kwargs)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(pyvim, "SmartConnect", smart_connect)
    return calls


def test_connect_login_rejected_has_no_password(monkeypatch):
    calls = _smart_connect(monkeypatch, vim.fault.InvalidLogin())
    with pytest.raises(VsphereError) as exc:
        vsphere_host.connect(SERVER, USER, PASSWORD, insecure=False)
    assert str(exc.value) == "login rejected"
    assert exc.value.__cause__ is None and exc.value.__suppress_context__
    assert calls == [
        {"host": SERVER, "user": USER, "pwd": PASSWORD, "disableSslCertValidation": False}
    ]


def test_connect_certificate_error(monkeypatch):
    _smart_connect(monkeypatch, ssl.SSLCertVerificationError(1, "certificate verify failed"))
    with pytest.raises(VsphereError, match="^certificate not trusted, set insecure: true"):
        vsphere_host.connect(SERVER, USER, PASSWORD, insecure=False)


def test_connect_does_not_answer_names_the_type_only(monkeypatch):
    _smart_connect(monkeypatch, ConnectionRefusedError(61, f"refused for {PASSWORD}"))
    with pytest.raises(VsphereError) as exc:
        vsphere_host.connect(SERVER, USER, PASSWORD, insecure=True)
    assert str(exc.value) == f"{SERVER} does not answer: ConnectionRefusedError"


def test_connect_not_a_vim_server(monkeypatch):
    _smart_connect(monkeypatch, Exception(f"{SERVER}:443 is not a VIM server"))
    with pytest.raises(VsphereError) as exc:
        vsphere_host.connect(SERVER, USER, PASSWORD, insecure=False)
    assert str(exc.value) == f"{SERVER} does not answer: Exception"


def test_connect_retrieve_content_fault_is_mapped(monkeypatch):
    def retrieve_content():
        raise vim.fault.NoPermission()

    _smart_connect(monkeypatch, SimpleNamespace(RetrieveContent=retrieve_content))
    with pytest.raises(VsphereError) as exc:
        vsphere_host.connect(SERVER, USER, PASSWORD, insecure=False)
    assert str(exc.value) == f"{SERVER} does not answer: NoPermission"


def test_connect_and_close(monkeypatch):
    si = SimpleNamespace(RetrieveContent=lambda: SimpleNamespace())
    _smart_connect(monkeypatch, si)
    disconnected = []
    monkeypatch.setattr(pyvim, "Disconnect", disconnected.append)
    inventory = vsphere_host.connect(SERVER, USER, PASSWORD, insecure=True)
    assert isinstance(inventory, PyvmomiInventory)
    inventory.close()
    assert disconnected == [si]


class _View:
    def __init__(self, objects):
        self.view = objects
        self.destroyed = False

    def Destroy(self):  # noqa: N802 (pyvmomi's spelling)
        self.destroyed = True


class _ViewManager:
    """Answers a container view with the objects listed for its first type."""

    def __init__(self, by_type=None, fault=None):
        self.by_type = by_type or {}
        self.fault = fault
        self.requests = []
        self.views = []

    def CreateContainerView(self, container, types, recursive):  # noqa: N802
        self.requests.append((container, list(types), recursive))
        if self.fault:
            raise self.fault
        view = _View(self.by_type.get(types[0], []))
        self.views.append(view)
        return view


ROOT_FOLDER = SimpleNamespace(name="Datacenters")


def _inventory(view_manager):
    content = SimpleNamespace(viewManager=view_manager, rootFolder=ROOT_FOLDER)
    return PyvmomiInventory(SimpleNamespace(RetrieveContent=lambda: content))


def test_datacenters_over_a_container_view():
    manager = _ViewManager({vim.Datacenter: [SimpleNamespace(name="dc1")]})
    assert _inventory(manager).datacenters() == ["dc1"]
    assert manager.requests == [(ROOT_FOLDER, [vim.Datacenter], True)]
    assert all(v.destroyed for v in manager.views)


def _datacenter_inventory(datacenter, by_type=None):
    """An inventory whose one datacenter is `datacenter`, other views from `by_type`."""
    return _inventory(_ViewManager({vim.Datacenter: [datacenter], **(by_type or {})}))


def test_folders_walk_the_parents_up_to_the_vm_folder():
    vm_folder = SimpleNamespace(name="vm", parent=None)
    labs = SimpleNamespace(name="labs", parent=vm_folder)
    olab = SimpleNamespace(name="olab", parent=labs)
    dc = SimpleNamespace(name="dc1", vmFolder=vm_folder)
    inventory = _datacenter_inventory(dc, {vim.Folder: [labs, olab]})
    assert inventory.folders("dc1") == ["labs", "labs/olab"]


def _portgroup(name, uplink):
    """A distributed port group: the type check needs the pyvmomi class, the rest is plain."""
    kind = type("FakePortgroup", (vim.dvs.DistributedVirtualPortgroup,), {})
    kind.name, kind.config = name, SimpleNamespace(uplink=uplink)
    return kind("dvportgroup-1")


def test_portgroups_skip_the_uplink_port_group():
    networks = [
        SimpleNamespace(name="VM Network"),
        _portgroup("PG-LAB-MGMT", uplink=False),
        _portgroup("DSwitch-Lab-DVUplinks", uplink=True),
    ]
    inventory = _datacenter_inventory(SimpleNamespace(name="dc1", network=networks))
    assert inventory.portgroups("dc1") == ["VM Network", "PG-LAB-MGMT"]


def test_datastores_without_free_space_count_as_zero():
    stores = [
        SimpleNamespace(name="datastore1", summary=SimpleNamespace(freeSpace=900 * 1024**3)),
        SimpleNamespace(name="datastore2", summary=SimpleNamespace(freeSpace=None)),
    ]
    inventory = _datacenter_inventory(SimpleNamespace(name="dc1", datastore=stores))
    assert inventory.datastores("dc1") == [("datastore1", 900), ("datastore2", 0)]


def test_lookup_fault_names_the_type():
    inventory = _inventory(_ViewManager(fault=vim.fault.NoPermission()))
    with pytest.raises(VsphereError) as exc:
        inventory.datacenters()
    assert str(exc.value) == "datacenters not readable: NoPermission"


def test_lookup_dropped_session_names_the_type():
    inventory = _inventory(_ViewManager(fault=http.client.BadStatusLine("")))
    with pytest.raises(VsphereError) as exc:
        inventory.datacenters()
    assert str(exc.value) == "datacenters not readable: BadStatusLine"


def test_fake_inventory_round_trip():
    inventory = FakeInventory(EXAMPLE_INVENTORY)
    assert inventory.datacenters() == ["dc1"]
    assert inventory.clusters("dc1") == ["cluster1"]
    assert inventory.datastores("dc1") == [("datastore1", 900)]
    assert inventory.switches("dc1") == ["DSwitch-Lab"]
    assert inventory.portgroups("dc1") == ["PG-LAB-MGMT", "PG-LAB-OUT", "VM Network"]
    assert inventory.folders("dc1") == ["olab"]
    assert inventory.hosts("dc1", "cluster1") == ["esx1.example.net"]
    assert inventory.drs_enabled("dc1", "cluster1") is True
    assert inventory.template("dc1", "olab-ubuntu-26.04-20260927") == "template"
    assert inventory.template("dc1", "missing") is None
    assert inventory.privileges() == REQUIRED_PRIVILEGES
    assert FakeInventory(EXAMPLE_INVENTORY, frozenset({"System.View"})).privileges() == {
        "System.View"
    }
    with pytest.raises(VsphereError, match="datacenter dc9 not found"):
        inventory.clusters("dc9")
    inventory.close()


def test_fake_vsphere_records_calls_without_the_password(fake_vsphere):
    inventory = vsphere_host.connect(SERVER, USER, PASSWORD, insecure=False)
    assert inventory.datacenters() == ["dc1"]
    assert fake_vsphere.calls == [(SERVER, USER, False)]
    fake_vsphere(FakeInventory(EXAMPLE_INVENTORY, login=False))
    with pytest.raises(VsphereError, match="^login rejected$"):
        vsphere_host.connect(SERVER, USER, PASSWORD, insecure=True)
    assert PASSWORD not in repr(vars(fake_vsphere))
    with pytest.raises(AssertionError):
        vsphere_host.connect(SERVER, USER, "", insecure=True)


class _Granted:
    def __init__(self, privs):
        self.privAvailability = [type("P", (), {"privId": p, "isGranted": True})() for p in privs]


class _Stub:
    """The smallest pyvmomi service instance `privileges` and `_cluster` read."""

    def __init__(self, root_privs, cluster_privs):
        self.asked = []
        self._root = type("Folder", (), {"name": "root"})()
        self._cluster = type("Cluster", (), {"name": "cluster1"})()
        dc = type("DC", (), {"name": "dc1", "hostFolder": "host-folder"})()
        self._by_container = {"root": [dc], "host-folder": [self._cluster]}
        self._privs = {id(self._root): root_privs, id(self._cluster): cluster_privs}
        outer = self

        class ViewManager:
            def CreateContainerView(self, container, kinds, recursive):  # noqa: N802
                key = "root" if container is outer._root else container
                view = outer._by_container.get(key, [])
                return type("V", (), {"view": view, "Destroy": lambda self: None})()

        class AuthorizationManager:
            def FetchUserPrivilegeOnEntities(self, entities, userName):  # noqa: N802,N803
                outer.asked.append(entities)
                return [_Granted(outer._privs[id(e)]) for e in entities]

        self.content = type(
            "Content",
            (),
            {
                "rootFolder": self._root,
                "viewManager": ViewManager(),
                "authorizationManager": AuthorizationManager(),
                "sessionManager": type(
                    "SM", (), {"currentSession": type("S", (), {"userName": "u"})()}
                )(),
            },
        )()

    def RetrieveContent(self):  # noqa: N802
        return self.content


def _stub(root_privs=frozenset({"System.View"}), cluster_privs=frozenset()):
    si = _Stub(root_privs, cluster_privs)
    return vsphere_host.PyvmomiInventory(si), si


def test_privileges_without_a_cluster_read_the_root_folder():
    inventory, si = _stub(root_privs=frozenset({"System.View"}))
    assert inventory.privileges() == {"System.View"}
    assert si.asked[-1] == [si.content.rootFolder]


def test_privileges_are_read_on_the_cluster_when_one_is_named():
    inventory, si = _stub(
        root_privs=frozenset({"System.View"}),
        cluster_privs=frozenset({"Host.Inventory.EditCluster"}),
    )
    assert inventory.privileges(("dc1", "cluster1")) == {"Host.Inventory.EditCluster"}
    assert si.asked[-1] != [si.content.rootFolder]
