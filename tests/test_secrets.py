# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
import olab.secrets as olab_secrets
from olab.secrets import KEYS, MONITORING_KEYS, ensure_secrets


def test_generated_passwords_never_start_with_a_dash(tmp_path, monkeypatch):
    # Command-line tools such as OpenNMS's scvcli read a leading dash as an option (#62).
    values = iter(["-dash-first", "plain-1", "plain-2", "plain-3"])
    monkeypatch.setattr(olab_secrets.secrets, "token_urlsafe", lambda n: next(values))
    data = ensure_secrets(tmp_path)
    assert set(data) == set(KEYS)
    assert not any(v.startswith("-") for v in data.values())


def test_extra_keys_generated(tmp_path):
    data = ensure_secrets(tmp_path, KEYS + MONITORING_KEYS)
    assert set(data) == set(KEYS) | {"grafana_admin_password", "pgadmin_admin_password"}
    assert all(data[k] for k in MONITORING_KEYS)


def test_extra_keys_added_to_existing_file_keep_old_values(tmp_path):
    first = ensure_secrets(tmp_path)
    data = ensure_secrets(tmp_path, KEYS + MONITORING_KEYS)
    assert all(data[k] == first[k] for k in KEYS)
    assert set(data) == set(KEYS) | set(MONITORING_KEYS)
