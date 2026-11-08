# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import pytest
import yaml

from olab import cli, proxmox
from tests.helpers import EXAMPLE, EXAMPLE_API, ROOT, TOKEN, FakeApi


@pytest.fixture(autouse=True)
def _no_host_home(monkeypatch):
    """OLAB_HOST_HOME from the caller's shell or the container must not change key paths."""
    monkeypatch.delenv("OLAB_HOST_HOME", raising=False)


@pytest.fixture
def lab(tmp_path, monkeypatch, fake_api):
    """A config in tmp_path, a state dir in tmp_path, OLAB_HOME at the repo, the fake API."""
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "id.pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey olab@example.net\n")
    (keys / "id").write_text("not a real key\n")
    cfg = yaml.safe_load(EXAMPLE.read_text())
    cfg["ssh_public_key"] = str(keys / "id.pub")
    cfg["ssh_private_key"] = str(keys / "id")
    cfg_path = tmp_path / "config.yml"
    cfg_path.write_text(yaml.safe_dump(cfg))
    state = tmp_path / "state"
    monkeypatch.setenv("OLAB_CONFIG", str(cfg_path))
    monkeypatch.setenv("OLAB_STATE_DIR", str(state))
    monkeypatch.setenv("OLAB_HOME", str(ROOT))
    monkeypatch.delenv("OLAB_COLLECTIONS", raising=False)
    monkeypatch.delenv("TF_PLUGIN_CACHE_DIR", raising=False)
    monkeypatch.setenv("PROXMOX_VE_API_TOKEN", TOKEN)
    monkeypatch.setattr(cli, "_sleep", lambda s: None)
    return {"tmp": tmp_path, "state": state, "cfg": cfg, "cfg_path": cfg_path, "api": fake_api}


class _ApiFactory:
    """Builds FakeApi clients and records each (endpoint, token, insecure) it was given.

    Call it with `(responses, token_ok=True)` to change the canned answers.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None, bool]] = []
        self.responses = EXAMPLE_API
        self.token_ok = True

    def __call__(self, responses, token_ok=True) -> None:
        self.responses = responses
        self.token_ok = token_ok

    def build(self, endpoint, token, insecure):
        self.calls.append((endpoint, token, insecure))
        return FakeApi(self.responses, self.token_ok, token)


@pytest.fixture
def fake_api(monkeypatch):
    """Replace olab.proxmox.api_factory with FakeApi answering EXAMPLE_API."""
    factory = _ApiFactory()
    monkeypatch.setattr(proxmox, "api_factory", factory.build)
    return factory
