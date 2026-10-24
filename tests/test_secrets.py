# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import olab.secrets as olab_secrets
from olab.secrets import KEYS, ensure_secrets


def test_generated_passwords_never_start_with_a_dash(tmp_path, monkeypatch):
    # Command-line tools such as OpenNMS's scvcli read a leading dash as an option (#62).
    values = iter(["-dash-first", "plain-1", "plain-2", "plain-3"])
    monkeypatch.setattr(olab_secrets.secrets, "token_urlsafe", lambda n: next(values))
    data = ensure_secrets(tmp_path)
    assert set(data) == set(KEYS)
    assert not any(v.startswith("-") for v in data.values())
