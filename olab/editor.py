# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""The stack editor: what someone can pick, and the bundle or spec file their choices become.

This module knows which components a stack may have, what each one brings in, how small it
may be and which version it runs. `form` tells the page. The other functions take the
page's choices:

    {"provider": "compose", "name": "my-stack", "store": "rrd",
     "components": ["minion"], "sizes": {"core": {"cpu": 2, "memory": 6}}}

`components` holds the picked options, `sizes` the CPUs and GiB that differ from the
minimum. Both may be missing. A bad choice raises SpecError, whose path names the choice,
such as `sizes.core.memory`.
"""

from __future__ import annotations

import io
import re
import tarfile
import time
from dataclasses import dataclass
from ipaddress import IPv4Network
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from olab.allocate import allocate_bundle
from olab.compose import bundle_ports, check_spec, render_bundle, secret_keys
from olab.kinds import KINDS
from olab.secrets import new_secrets
from olab.sizes import CORES, MEMORY_GIB
from olab.spec import Spec, SpecError, parse_spec

# The newest release of each image. Every olab release ships the ones it was tested with.
_HORIZON = "37.0.0"  # renovate: docker=opennms/horizon
_POSTGRESQL = "18.7"  # renovate: docker=postgres
_VICTORIAMETRICS = "1.158.0"  # renovate: docker=victoriametrics/victoria-metrics
_MIMIR = "3.2.7"  # renovate: docker=grafana/mimir
_KAFKA = "4.4.0"  # renovate: docker=apache/kafka
_ELASTICSEARCH = "9.6.0"  # renovate: docker=docker.elastic.co/elasticsearch/elasticsearch
_GRAFANA = "13.4.0"  # renovate: docker=grafana/grafana
_PROMETHEUS = "3.17.0"  # renovate: docker=quay.io/prometheus/prometheus
_PYROSCOPE = "2.5.1"  # renovate: docker=grafana/pyroscope
_KAFBAT = "1.5.1"  # renovate: docker=ghcr.io/kafbat/kafka-ui
_PGADMIN = "9.20"  # renovate: docker=dpage/pgadmin4
# The release that the labmonkeys.nl6 collection in ansible/requirements.yml pins, as in the
# catalog. Renovate moves the pin.
_NL6 = "0.41.0"

_PROVIDER = "compose"
# Next to the 198.18.0.0/16 that `olab up` takes by default, so a stack and a lab can run
# side by side. Two stacks cannot: they also publish the same ports.
_SUBNETS = IPv4Network("198.19.0.0/16")
# `olab up` names its Compose projects olab-<lab>.
_LAB_PREFIX = "olab-"


@dataclass(frozen=True)
class _Part:
    """One row of the form. Its id is the component's name in the spec and the stack.

    `group` is base (always in), store (exactly one), option or tooling (picked) or added
    (comes with a part that needs it). `cpu` and `memory`, in GiB, are the minimum and the default.
    `networks` is None for a part on every network of the stack.

    `kind` is None for a part that the Core brings along. It is a choice on the page and no
    component of the stack, so it has no version, size or network.
    """

    kind: str | None
    label: str
    about: str
    group: str
    version: str = ""
    cpu: int = 0
    memory: int = 0
    networks: tuple[str, ...] | None = ()
    needs: tuple[str, ...] = ()


# In the order of the page. The first store is the default.
_PARTS: dict[str, _Part] = {
    "core": _Part(
        kind="opennms-core",
        label="Core",
        about="OpenNMS Horizon with the web UI",
        group="base",
        version=_HORIZON,
        cpu=2,
        memory=4,
        networks=None,
    ),
    "postgresql": _Part(
        kind="postgresql",
        label="PostgreSQL",
        about="Stores inventory, events and alarms",
        group="base",
        version=_POSTGRESQL,
        cpu=1,
        memory=1,
        networks=("db",),
    ),
    # What a Core without a metric store does.
    "rrd": _Part(
        kind=None,
        label="RRDtool",
        about="Comes with the Core and needs no extra resources. Keeps metrics for a year.",
        group="store",
    ),
    "victoriametrics": _Part(
        kind="victoriametrics",
        label="VictoriaMetrics",
        about="Keeps metrics for 30 days, or for 1 day in an olab lab",
        group="store",
        version=_VICTORIAMETRICS,
        cpu=1,
        memory=1,
        networks=("metrics",),
    ),
    "mimir": _Part(
        kind="mimir",
        label="Mimir",
        about="Keeps metrics without a limit",
        group="store",
        version=_MIMIR,
        cpu=1,
        memory=1,
        networks=("metrics",),
    ),
    "minion": _Part(
        kind="opennms-minion",
        label="Minion",
        about="Monitors from a remote location. Adds Kafka.",
        group="option",
        version=_HORIZON,
        cpu=1,
        memory=1,
        networks=("msgbus",),
        needs=("kafka",),
    ),
    "elasticsearch": _Part(
        kind="elasticsearch",
        label="Elasticsearch",
        about="Stores flows",
        group="option",
        version=_ELASTICSEARCH,
        cpu=1,
        memory=2,
        networks=("es",),
    ),
    "sentinel": _Part(
        kind="opennms-sentinel",
        label="Sentinel",
        about="Processes flows outside the Core. Adds Kafka and Elasticsearch.",
        group="option",
        version=_HORIZON,
        cpu=1,
        memory=1,
        networks=("db", "msgbus", "es"),
        needs=("kafka", "elasticsearch"),
    ),
    "nl6": _Part(
        kind="nl6",
        label="nl6",
        about="Simulates network devices for the Core to monitor",
        group="tooling",
        version=_NL6,
        cpu=1,
        memory=1,
        networks=("sim",),
    ),
    # The Core is on every network, so each app reaches it and what it reads.
    "grafana": _Part(
        kind="grafana",
        label="Grafana",
        about="Dashboards for the metrics, the profiles and OpenNMS",
        group="tooling",
        version=_GRAFANA,
        cpu=1,
        memory=1,
        networks=("metrics",),
    ),
    "prometheus": _Part(
        kind="prometheus",
        label="Prometheus",
        about="Scrapes the JVMs of Core, Minion and Sentinel",
        group="tooling",
        version=_PROMETHEUS,
        cpu=1,
        memory=1,
        networks=("metrics", "msgbus"),
    ),
    "pyroscope": _Part(
        kind="pyroscope",
        label="Pyroscope",
        about="Profiles the Core",
        group="tooling",
        version=_PYROSCOPE,
        cpu=1,
        memory=1,
        networks=("metrics",),
    ),
    "kafbat": _Part(
        kind="kafbat",
        label="Kafbat",
        about="A web UI for Kafka. Adds Kafka.",
        group="tooling",
        version=_KAFBAT,
        cpu=1,
        memory=1,
        networks=("msgbus",),
        needs=("kafka",),
    ),
    "pgadmin": _Part(
        kind="pgadmin",
        label="pgAdmin",
        about="A web UI for PostgreSQL",
        group="tooling",
        version=_PGADMIN,
        cpu=1,
        memory=1,
        networks=("db",),
    ),
    "kafka": _Part(
        kind="kafka",
        label="Kafka",
        about="Carries messages to and from the Core",
        group="added",
        version=_KAFKA,
        cpu=1,
        memory=1,
        networks=("msgbus",),
    ),
}


def form() -> dict[str, Any]:
    """What the page offers, as JSON data: the providers, a stack name and the parts.

    Each part names the providers that run it. A part the Core brings along runs where the
    Core does.
    """
    return {
        "providers": [_PROVIDER],
        "name": "my-stack",
        "components": [
            {
                "id": key,
                "label": part.label,
                "about": part.about,
                "group": part.group,
                "version": part.version,
                "cpu": part.cpu,
                "memory": part.memory,
                "needs": list(part.needs),
                "providers": sorted(KINDS[part.kind or _PARTS["core"].kind].providers),
                "ports": [
                    {"label": f"{part.label} {what}", "port": port}
                    for what, port in (bundle_ports(part.kind) if part.kind else {}).items()
                ],
            }
            for key, part in _PARTS.items()
        ],
    }


def _group(name: str) -> list[str]:
    return [key for key, part in _PARTS.items() if part.group == name]


def _picked(choices: dict[str, Any]) -> list[str]:
    """The ids of the stack's components, in page order, with what the options need."""
    store, options = choices.get("store"), choices.get("components", [])
    if store not in _group("store"):
        raise SpecError("store", f"pick one of {_group('store')}")
    choosable = _group("option") + _group("tooling")
    if not isinstance(options, list) or not all(o in choosable for o in options):
        raise SpecError("components", f"must be a list of {choosable}")
    picked = {*_group("base"), store, *options}
    picked |= {need for key in picked for need in _PARTS[key].needs}
    return [key for key, part in _PARTS.items() if key in picked and part.kind]


def _size(sizes: dict[str, Any], key: str) -> dict[str, Any]:
    """The spec's `resources` of the part `key`."""
    part, size = _PARTS[key], sizes.get(key, {})
    if not isinstance(size, dict):
        raise SpecError(f"sizes.{key}", "must be a mapping")
    out = {}
    for name, low, high in (("cpu", part.cpu, CORES[1]), ("memory", part.memory, MEMORY_GIB[1])):
        value = size.get(name, low)
        # type(), because True is an int too.
        if type(value) is not int or not low <= value <= high:
            unit = "CPUs" if name == "cpu" else "GiB"
            raise SpecError(
                f"sizes.{key}.{name}", f"must be a whole number from {low} to {high} {unit}"
            )
        out[name] = value
    return {"cpu": out["cpu"], "memory": f"{out['memory']}Gi"}


def _spec_data(choices: dict[str, Any]) -> dict[str, Any]:
    """The choices as the content of a spec file."""
    if choices.get("provider") != _PROVIDER:
        raise SpecError("provider", f"must be {_PROVIDER}")
    name = choices.get("name")
    # The spec's own rule for a name, in words: its refusal quotes the pattern.
    # fullmatch, because the name becomes a file name and part of an HTTP header, and $
    # would also match before a final newline.
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,19}", name):
        raise SpecError(
            "name", "use 1 to 20 lowercase letters, digits and dashes, starting with a letter"
        )
    if name.startswith(_LAB_PREFIX):
        raise SpecError(
            "name", f"names that start with {_LAB_PREFIX} belong to the labs of olab up"
        )
    sizes = choices.get("sizes", {})
    if not isinstance(sizes, dict):
        raise SpecError("sizes", "must be a mapping")
    picked = _picked(choices)
    in_use = dict.fromkeys(net for key in picked for net in _PARTS[key].networks or ())
    components = {}
    for key in picked:
        networks = list(_PARTS[key].networks or in_use)
        components[key] = {
            "kind": _PARTS[key].kind,
            "version": _PARTS[key].version,
            "resources": _size(sizes, key),
            "networks": networks,
        }
        # The simulated devices sit behind nl6, so whoever shares its network routes to them.
        if key != "nl6" and "nl6" in picked and "sim" in networks:
            components[key]["routes"] = [{"via": "nl6"}]
    return {"olab": 2, "name": name, "components": components}


def stack_spec(choices: dict[str, Any]) -> Spec:
    """The choices as a spec that the compose provider accepts."""
    spec = parse_spec(_spec_data(choices), Path())
    check_spec(spec)
    return spec


def spec_file(choices: dict[str, Any]) -> str:
    """The text of a spec file that `olab up` runs as a lab with the same components.

    The lab is not the bundle: it has the ports, passwords and settings of every Compose lab.
    """
    name = stack_spec(choices).name
    # None puts the resources and the networks on one line each, as the catalog has them.
    data = yaml.safe_dump(_spec_data(choices), sort_keys=False, default_flow_style=None)
    return f"# Run it with: olab up -f {name}.yml --provider {_PROVIDER}\n---\n{data}"


def preview(choices: dict[str, Any]) -> str:
    """The stack's `compose.yml`, the same text that `archive` packs."""
    spec = stack_spec(choices)
    return render_bundle(spec, allocate_bundle(spec, _SUBNETS), {})["compose.yml"]


def archive(choices: dict[str, Any]) -> bytes:
    """The stack as a tar.gz of one directory, named like the stack, with new passwords.

    Only `.env` is private to its owner. The containers read the other files as users of
    their own, so everyone may.
    """
    spec = stack_spec(choices)
    files = render_bundle(spec, allocate_bundle(spec, _SUBNETS), new_secrets(secret_keys(spec)))
    root = PurePosixPath(spec.name)
    now = int(time.time())
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:

        def add(path: PurePosixPath, mode: int, content: bytes | None) -> None:
            info = tarfile.TarInfo(str(path))
            info.mode, info.mtime = mode, now
            if content is None:
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            else:
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))

        paths = [root / path for path in files]
        # Parents first. The last parent of a relative path is ".".
        for directory in sorted({p for path in paths for p in list(path.parents)[:-1]}):
            add(directory, 0o755, None)
        for path, content in zip(paths, files.values(), strict=True):
            add(path, 0o600 if path.name == ".env" else 0o644, content.encode())
    return out.getvalue()
