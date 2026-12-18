# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Guards for the user docs in website/docs: plain Markdown that names real commands."""

import contextlib
import dataclasses
import io
import itertools
import json
import re
import shlex
from pathlib import Path

import pytest
import yaml

from olab import __version__, checks, compose, config, vsphere_host
from olab.cli import _parser
from olab.compose import _RECIPES
from olab.kinds import KINDS, VM_PROVIDERS, Kind

ROOT = Path(__file__).parent.parent
DOCS = ROOT / "website" / "docs"


def pages() -> list[Path]:
    return sorted(DOCS.rglob("*.md"))


def fenced_blocks(path: Path, lang: str) -> list[str]:
    """The bodies of the fenced code blocks of one language."""
    return re.findall(rf"^```{lang}\n(.*?)^```$", path.read_text(), re.M | re.S)


def section(text: str, heading: str) -> str:
    """The text from one heading line to the next heading of the same or a higher level."""
    text = re.sub(r"^```.*?^```$", "", text, flags=re.M | re.S)
    level = len(heading) - len(heading.lstrip("#"))
    head = re.search(rf"^{re.escape(heading)}$", text, re.M)
    assert head, f"no heading {heading!r}"
    rest = text[head.end() :]
    end = re.search(rf"^#{{1,{level}}} ", rest, re.M)
    return rest[: end.start()] if end else rest


def first_cells(text: str) -> list[str]:
    """The code-font tokens in the first cell of each table row: | `-f`, `--file` | gives both."""
    text = re.sub(r"^```.*?^```$", "", text, flags=re.M | re.S)
    cells = re.findall(r"^\| ([^|]*) \|", text, re.M)
    return [token for cell in cells for token in re.findall(r"`([^`]+)`", cell)]


def subcommands() -> dict:
    return _parser()._subparsers._group_actions[0].choices


def test_pages_are_plain_markdown():
    assert pages(), f"no pages in {DOCS}"
    for page in pages():
        for no, line in enumerate(page.read_text().splitlines(), 1):
            assert not line.startswith(":::"), f"{page}:{no}: admonition"
            assert not line.startswith("import "), f"{page}:{no}: MDX import"
            assert "—" not in line, f"{page}:{no}: em-dash"


def test_doc_commands_exist_in_the_cli():
    commands = _parser()._subparsers._group_actions[0].choices
    seen = 0
    for page in pages():
        for block in fenced_blocks(page, "sh"):
            for line in block.splitlines():
                if not line.startswith("olab "):
                    continue
                words = shlex.split(line)[1:]
                seen += 1
                if words == ["--version"]:
                    continue
                assert words[0] in commands, f"{page}: unknown subcommand in `{line}`"
                options = commands[words[0]]._option_string_actions
                for word in words[1:]:
                    if word.startswith("-"):
                        assert word.split("=")[0] in options, f"{page}: unknown option in `{line}`"
                # The names exist. Now the whole line must parse: required arguments and choices.
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    try:
                        _parser().parse_args(words)
                    except SystemExit:
                        pytest.fail(f"{page}: `{line}` does not parse: {err.getvalue().strip()}")
    assert seen >= 10, f"only {seen} olab commands found in sh blocks, the test reads nothing"


def test_config_reference_matches_the_example():
    example = yaml.safe_load((ROOT / "tests" / "fixtures" / "config.example.yml").read_text())
    blocks = [
        yaml.safe_load(b)
        for b in fenced_blocks(DOCS / "reference" / "configuration" / "config-file.md", "yaml")
    ]
    for name, provider in example["providers"].items():
        assert any(b.get("providers", {}).get(name) == provider for b in blocks), name


def test_privilege_pages_list_what_the_checks_require():
    proxmox = (DOCS / "reference" / "configuration" / "proxmox-privileges.md").read_text()
    for privilege in checks.REQUIRED_PRIVILEGES | checks.GUEST_AGENT_PRIVILEGES:
        assert f"- `{privilege}`" in proxmox, privilege
    vsphere = (DOCS / "reference" / "configuration" / "vsphere-privileges.md").read_text()
    for privilege in vsphere_host.REQUIRED_PRIVILEGES:
        assert f"- `{privilege}`" in vsphere, privilege
    listed = re.findall(r"^- `([A-Za-z.]+)`$", vsphere, re.M)
    assert set(listed) == vsphere_host.REQUIRED_PRIVILEGES


HEADINGS = [
    "## Before you start",
    "## 1. Install olab",
    "## 2. Write the config",
    "## 3. Prepare the host",
    "## 4. Bring up the first lab",
    "## 5. Tear it down",
    "## Next",
]
# The words that give away another hypervisor on a quickstart page.
FOREIGN = {
    "kvm": ["Proxmox", "vSphere", "vCenter", "VMware", "ESXi"],
    "proxmox": ["KVM", "libvirt", "virsh", "vSphere", "vCenter", "VMware", "ESXi"],
    "vsphere": ["Proxmox", "KVM", "libvirt", "virsh"],
}


@pytest.mark.parametrize("name", sorted(FOREIGN))
def test_quickstart_shape(name):
    text = (DOCS / "quickstart" / f"{name}.md").read_text()
    lines = text.splitlines()
    assert [ln for ln in lines if ln.startswith("## ")] == HEADINGS
    assert len(lines) <= 90, f"{name}.md has {len(lines)} lines, the limit is 90"
    for word in FOREIGN[name]:
        assert word not in text, f"{name}.md names {word}"


INSTALL_PAGES = [
    ROOT / "README.md",
    *(DOCS / "quickstart" / f"{n}.md" for n in [*sorted(FOREIGN), "compose"]),
]


def release_base() -> str:
    """Where this repository serves the assets of the current release.

    The host and the repository come from the release badge in the README, which the fork
    points at itself. A page that downloads from another repository gets that one's wrapper,
    and with it that one's image.
    """
    badge = re.search(r"\]\((https://[^)\s]+)/releases/latest\)", (ROOT / "README.md").read_text())
    assert badge, "the README has no release badge"
    return f"{badge[1]}/releases/download/v{__version__}"


@pytest.mark.parametrize("page", INSTALL_PAGES, ids=lambda p: p.name)
def test_install_downloads_the_released_wrapper(page):
    blocks = "\n".join(fenced_blocks(page, "sh"))
    base = release_base()
    urls = re.findall(r"https://\S+/releases/download/\S+", blocks)
    assert urls and all(u.startswith(f"{base}/") for u in urls), f"{page.name}: {urls}"
    assert blocks.count(f"curl -fsSL -o ~/.local/bin/olab {base}/olab\n") == 1
    assert "chmod 0755 ~/.local/bin/olab" in blocks
    assert "0755 bin/olab" not in blocks, f"{page.name} still installs from a checkout"


def test_readme_says_what_a_good_checksum_prints():
    # BSD sha256sum prints nothing and exits 0 when no line matches, so silence is not a pass.
    assert "`olab: OK`" in section((ROOT / "README.md").read_text(), "## Install")


def test_readme_lists_what_the_wrapper_needs():
    text = section((ROOT / "README.md").read_text(), "## Install")
    for word in ("Linux", "macOS", "Windows is not supported", "Docker", "Podman", "curl", "PATH"):
        assert word in text, word
    assert "amd64" in text and "arm64" in text
    assert "website/docs/reference/commands/index.md" in text


def prose_lines(path: Path) -> set[str]:
    """The prose of a Markdown file, one normalised entry per line of 40 characters or more.

    List items count, without their marker. Code blocks, tables and headings do not.
    Case and code-font marks are dropped, so a lightly edited copy still matches.
    """
    text = re.sub(r"^```.*?^```$", "", path.read_text(), flags=re.M | re.S)
    found = set()
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", line.strip())
        if re.match(r"[|#]", line):
            continue
        line = re.sub(r"\s+", " ", line.replace("`", "")).lower().rstrip(".")
        if len(line) >= 40:
            found.add(line)
    return found


def test_prose_lines_match_a_short_reworded_list_item(tmp_path):
    readme, page = tmp_path / "a.md", tmp_path / "b.md"
    readme.write_text("- Run `olab prepare` once per hypervisor first.\n")
    page.write_text("Run olab Prepare once per   hypervisor first\n")
    assert 40 <= len("run olab prepare once per hypervisor first") < 60
    assert prose_lines(readme) & prose_lines(page)


def test_readme_and_site_share_no_prose():
    readme = prose_lines(ROOT / "README.md")
    for page in pages():
        shared = readme & prose_lines(page)
        assert not shared, f"{page} repeats README lines: {sorted(shared)[:3]}"


def test_readme_anchors_resolve():
    readme = (ROOT / "README.md").read_text()
    headings = re.findall(
        r"^#+ (.+)$", re.sub(r"^```.*?^```$", "", readme, flags=re.M | re.S), re.M
    )
    slugs = {re.sub(r"[^a-z0-9 -]", "", h.lower()).replace(" ", "-") for h in headings}
    for anchor in re.findall(r"\]\(#([^)]+)\)", readme):
        assert anchor in slugs, f"README links to #{anchor}, which no heading has"


def test_readme_links_to_the_quickstarts():
    readme = (ROOT / "README.md").read_text()
    for name in ("compose", "kvm", "proxmox", "vsphere"):
        assert f"website/docs/quickstart/{name}.md" in readme


def test_readme_links_to_existing_pages():
    readme = (ROOT / "README.md").read_text()
    for target in re.findall(r"\]\((website/[^)#]+)", readme):
        assert (ROOT / target).is_file(), f"README links to {target}, which does not exist"


PROVIDER = {"kvm": "kvm", "proxmox": "proxmox", "vsphere": "vmware"}


@pytest.mark.parametrize("name", sorted(PROVIDER))
def test_quickstart_commands_name_the_provider(name):
    # Save keeps an existing default_provider, so a bare command may hit another hypervisor.
    page = DOCS / "quickstart" / f"{name}.md"
    lines = [ln for block in fenced_blocks(page, "sh") for ln in block.splitlines()]
    for command in ("olab prepare", "olab up"):
        found = [ln for ln in lines if ln.startswith(command)]
        assert found, f"{name}.md has no `{command}`"
        for line in found:
            assert f"--provider {PROVIDER[name]}" in line, line


@pytest.mark.parametrize("name", sorted(PROVIDER))
def test_quickstart_keeps_the_wizard_running(name):
    # `olab web` holds its shell, and Check on the Summary step needs the server
    # after `olab prepare`.
    text = (DOCS / "quickstart" / f"{name}.md").read_text()
    step = text[text.index("## 3. Prepare the host") : text.index("## 4.")]
    assert "second shell" in step


@pytest.mark.parametrize("name", sorted(PROVIDER))
def test_quickstart_says_how_to_open_opennms(name):
    text = (DOCS / "quickstart" / f"{name}.md").read_text()
    step = text[text.index("## 4.") : text.index("## 5.")]
    assert "`admin`/`admin`" in step


COMPOSE_QUICKSTART = DOCS / "quickstart" / "compose.md"
COMPOSE_HEADINGS = [
    "## Before you start",
    "## 1. Install olab",
    "## 2. Write the config",
    "## 3. Bring up the first lab",
    "## 4. Tear it down",
    "## Restart a routed service",
    "## Keep the lab as a Compose project",
    "## The Docker socket",
    "## What a Compose lab refuses",
    "## Next",
]


def test_compose_quickstart_shape():
    text = COMPOSE_QUICKSTART.read_text()
    lines = text.splitlines()
    assert [ln for ln in lines if ln.startswith("## ")] == COMPOSE_HEADINGS
    for word in ("Proxmox", "KVM", "libvirt", "vSphere", "VMware", "olab prepare", "olab web"):
        assert word not in text, f"compose.md names {word}"


def test_compose_quickstart_config_needs_no_ssh_keys():
    block = fenced_blocks(COMPOSE_QUICKSTART, "yaml")[0]
    assert yaml.safe_load(block) == {"providers": {"compose": {}}, "default_provider": "compose"}
    assert "{" not in block.replace("compose: {}", ""), "write the config in block style"


def test_compose_quickstart_commands_name_the_provider():
    lines = [ln for b in fenced_blocks(COMPOSE_QUICKSTART, "sh") for ln in b.splitlines()]
    ups = [ln for ln in lines if ln.startswith("olab up")]
    assert ups == ["olab up -f /opt/olab/catalog/compose-core-single.yml --provider compose"]


def test_compose_quickstart_says_what_the_socket_gives():
    text = section(COMPOSE_QUICKSTART.read_text(), "## The Docker socket")
    assert "root" in text and "DOCKER_HOST" in text


def test_compose_quickstart_lists_what_a_compose_lab_refuses():
    text = section(COMPOSE_QUICKSTART.read_text(), "## What a Compose lab refuses")
    refused = {"gateway", "measurement: true", "external", "post_deploy", "networks"}
    refused |= set(KINDS) - set(compose._RECIPES)
    for recipe in compose._RECIPES.values():
        for var, keys in recipe.vars.items():
            refused |= {var, *keys}
    missing = {word for word in refused if f"`{word}`" not in text}
    assert not missing, sorted(missing)


def test_vsphere_quickstart_states_what_the_template_fallback_needs():
    text = (DOCS / "quickstart" / "vsphere.md").read_text()
    step = text[text.index("## 3. Prepare the host") : text.index("## 4.")]
    assert "has not completed against a real vCenter" in step
    assert "create the VM folder" in step


def test_vsphere_privileges_page_does_not_credit_olab_check():
    # The vSphere gate proves the login only. The wizard's Password step reads the privileges.
    # The measurement section below is the one exception: for a lab with `measurement: true`
    # the gate does read MEASUREMENT_PRIVILEGES on the cluster, so that section may say so.
    text = (DOCS / "reference" / "configuration" / "vsphere-privileges.md").read_text()
    assert "olab check" not in text.split("## For a measurement lab")[0]
    assert "Password step" in text


def test_setup_does_not_install_the_site_packages():
    """npm install scripts must not run in jobs that hold release tokens (#294 review)."""
    makefile = (ROOT / "Makefile").read_text().split("\ninclude ", 1)[1]
    setup = re.search(r"^setup::\n((?:\t.*\n)+)", makefile, re.M)[1]
    assert "npm" not in setup
    assert "npm ci --ignore-scripts" in makefile
    assert re.search(r"^docs: website/node_modules/\.package-lock\.json", makefile, re.M)


def test_site_tooling_stays_out_of_the_sbom():
    syft = yaml.safe_load((ROOT / ".syft.yaml").read_text())
    assert "./website/**" in syft["exclude"]


def test_site_build_fails_on_broken_links():
    site = (ROOT / "website" / "docusaurus.config.js").read_text()
    for setting in ("onBrokenLinks", "onBrokenAnchors", "onBrokenMarkdownLinks"):
        assert f"{setting}: 'throw'" in site, setting


REFERENCE = DOCS / "reference"
COMMANDS = REFERENCE / "commands"


@pytest.mark.parametrize("name", sorted(subcommands()))
def test_command_page_lists_every_option(name):
    text = (COMMANDS / f"{name}.md").read_text()
    assert f"# olab {name}\n" in text
    assert "## Synopsis\n" in text
    wanted = set()
    for action in subcommands()[name]._actions:
        if action.dest != "help":
            wanted |= set(action.option_strings) or {action.dest}
    assert wanted, f"{name} has no arguments, the test reads nothing"
    assert set(first_cells(section(text, "## Options"))) == wanted


def test_command_pages_match_the_parser():
    names = {p.stem for p in COMMANDS.glob("*.md")} - {"index"}
    assert names == set(subcommands())
    index = (COMMANDS / "index.md").read_text()
    helps = {a.dest: a.help for a in _parser()._subparsers._group_actions[0]._choices_actions}
    assert set(helps) == set(subcommands())
    for name, text in helps.items():
        row = [ln for ln in index.splitlines() if ln.startswith(f"| [`olab {name}`]({name}.md) |")]
        assert len(row) == 1 and text in row[0], name
    assert "olab --version" in index


def test_doc_links_name_existing_files():
    seen = 0
    for page in pages():
        for target in re.findall(r"\]\(([^)#:]+\.md|[^)#:]*/)(?:#[^)]*)?\)", page.read_text()):
            seen += 1
            assert target.endswith(".md"), f"{page}: link to a directory: {target}"
            assert (page.parent / target).is_file(), f"{page}: {target} does not exist"
    assert seen >= 30


def test_no_reference_page_outside_the_three_groups():
    assert not list(REFERENCE.glob("*.md"))
    groups = {p.name for p in REFERENCE.iterdir() if p.is_dir()}
    assert groups == {"commands", "configuration", "lab-specs"}


NIC_KEYS = ("bridge", "network", "vlan", "portgroup")
CONFIG_HEADINGS = {
    "proxmox": "## Proxmox VE",
    "kvm": "## KVM",
    "vmware": "## vSphere",
    "compose": "## Compose",
}
CONFIG_PAGE = REFERENCE / "configuration" / "config-file.md"
CONFIG_SCHEMA = ROOT / "olab" / "schema" / "config-v1.json"


def accepted_nic_keys(provider: str) -> set[str]:
    """The NIC keys olab/config.py accepts for a provider, found by asking _nic_keys."""
    accepted = set()
    for n in range(1, len(NIC_KEYS) + 1):
        for combo in itertools.combinations(NIC_KEYS, n):
            try:
                config._nic_keys(dict.fromkeys(combo, "x"), provider, "p")
            except config.ConfigError:
                continue
            accepted |= set(combo)
    return accepted


def schema_leaves(node: dict, defs: dict, provider: str, prefix: str = "") -> dict[str, dict]:
    """The leaf schemas under one schema node, by dotted key. Arrays of objects are key[].leaf."""
    leaves = {}
    for name, sub in node.get("properties", {}).items():
        if "$ref" in sub:
            sub = defs[sub["$ref"].rsplit("/", 1)[1]]
        if name in NIC_KEYS and prefix in ("mgmt.", "outside."):
            if name not in accepted_nic_keys(provider):
                continue
        items = sub.get("items", {})
        if "properties" in sub:
            leaves |= schema_leaves(sub, defs, provider, f"{prefix}{name}.")
        elif "properties" in items:
            leaves |= schema_leaves(items, defs, provider, f"{prefix}{name}[].")
        else:
            leaves[prefix + name] = sub
    return leaves


def schema_keys(node: dict, defs: dict, provider: str, prefix: str = "") -> set[str]:
    return set(schema_leaves(node, defs, provider, prefix))


@pytest.mark.parametrize("provider", sorted(CONFIG_HEADINGS))
def test_config_reference_lists_every_key(provider):
    defs = json.loads(CONFIG_SCHEMA.read_text())["$defs"]
    wanted = schema_keys(defs[provider], defs, provider)
    # compose has one optional key; the VM floor guards the walker against finding few.
    assert len(wanted) >= (1 if provider == "compose" else 10)
    listed = first_cells(section(CONFIG_PAGE.read_text(), CONFIG_HEADINGS[provider]))
    assert set(listed) == wanted
    assert len(listed) == len(set(listed)), "a key has two rows"


def test_config_reference_lists_the_common_keys():
    schema = json.loads(CONFIG_SCHEMA.read_text())
    listed = first_cells(section(CONFIG_PAGE.read_text(), "## Common keys"))
    assert set(listed) == set(schema["properties"])


def test_nic_keys_differ_per_provider():
    assert accepted_nic_keys("proxmox") == {"bridge", "vlan"}
    assert accepted_nic_keys("kvm") == {"bridge", "network"}
    assert accepted_nic_keys("vmware") == {"portgroup"}


LAB_SPECS = REFERENCE / "lab-specs"
SPEC_SCHEMA = ROOT / "olab" / "schema" / "spec-v2.json"


def spec_defs() -> dict:
    return json.loads(SPEC_SCHEMA.read_text())


def lab_spec_cells(page: str, heading: str | None = None, until: str | None = None) -> set[str]:
    text = (LAB_SPECS / page).read_text()
    if heading:
        text = section(text, heading)
    if until:
        text = text.split(f"\n{until}\n", 1)[0]
    return set(first_cells(text))


def test_lab_spec_index_lists_the_top_level_fields():
    assert lab_spec_cells("index.md", "## Top level") == set(spec_defs()["properties"])


def test_lab_spec_index_names_the_format_version():
    row = next(
        r for r in (LAB_SPECS / "index.md").read_text().splitlines() if r.startswith("| `olab` |")
    )
    assert f"Must be `{spec_defs()['properties']['olab']['const']}`." in row


def test_components_page_lists_the_component_fields():
    wanted = set(spec_defs()["$defs"]["component"]["properties"]) - {"outside", "profiling"}
    assert len(wanted) >= 7
    assert lab_spec_cells("components.md", until="## Kinds") == wanted


def test_networks_page_lists_the_route_fields():
    routes = spec_defs()["$defs"]["component"]["properties"]["routes"]["items"]["properties"]
    assert lab_spec_cells("networks.md", "## Routes") == set(routes)


def test_gateway_and_monitoring_pages_list_their_fields():
    outside = spec_defs()["$defs"]["component"]["properties"]["outside"]["properties"]
    assert lab_spec_cells("gateway.md") == {"outside", *outside}
    assert lab_spec_cells("monitoring.md") == {"profiling"}


def test_external_hosts_page_lists_its_fields():
    wanted = set(spec_defs()["$defs"]["external"]["properties"])
    assert lab_spec_cells("external-hosts.md") == wanted


def kind_rows(heading: str) -> dict[str, list[str]]:
    """The cells after the first of each row in the kinds table under `heading`."""
    text = section((LAB_SPECS / "components.md").read_text(), heading)
    if heading == "## Kinds":
        text = text.split("\n### ")[0]
    rows = re.findall(r"^\| `([a-z0-9-]+)` \|(.*)\|$", text, re.M)
    assert len(rows) == len(dict(rows)), heading
    return {name: [c.strip() for c in cells.split("|")] for name, cells in rows}


def test_kinds_table_names_the_providers_of_each_kind():
    rows = kind_rows("## Kinds")
    assert rows.keys() == KINDS.keys()
    for name, kind in KINDS.items():
        assert rows[name][0] == ", ".join(sorted(kind.providers)), name


def test_kinds_table_states_the_default_disk():
    rows = kind_rows("### On a VM provider")
    assert set(rows) == {n for n, k in KINDS.items() if k.providers & VM_PROVIDERS}
    for name, cells in rows.items():
        assert f"{KINDS[name].default_disk_gb} GiB" in cells, name


def test_kinds_table_names_the_image_on_compose():
    rows = kind_rows("### On compose")
    assert rows.keys() == _RECIPES.keys()
    for name, recipe in _RECIPES.items():
        image = recipe.image.split(":")[0]
        assert rows[name][0].startswith(f"`{image}`"), name
        ports = ", ".join(f"`{p}` {n}" for p, n in recipe.ports.items()) or "none"
        assert rows[name][1] == ports, name


def test_config_reference_marks_nullable_keys():
    defs = json.loads(CONFIG_SCHEMA.read_text())["$defs"]
    text = CONFIG_PAGE.read_text()
    seen = 0
    for provider, heading in CONFIG_HEADINGS.items():
        for key, sub in schema_leaves(defs[provider], defs, provider).items():
            if "null" in sub.get("type", []):
                seen += 1
                cell = rf"^\| `{re.escape(key)}` \| ([^|]*) \|"
                row = re.search(cell, section(text, heading), re.M)
                assert row and "null" in row[1], f"{provider}.{key}"
    assert seen >= 5


def test_components_page_lists_every_kind():
    listed = first_cells(section((LAB_SPECS / "components.md").read_text(), "## Kinds"))
    assert set(listed) == set(KINDS)


GUIDES = DOCS / "build-your-own-lab"


@pytest.mark.parametrize(
    "guide, fields",
    [("gateway.md", "gateway.md"), ("monitoring-vm.md", "monitoring.md")],
)
def test_guide_links_to_the_fields_and_repeats_no_field_table(guide, fields):
    text = (GUIDES / guide).read_text()
    assert f"../reference/lab-specs/{fields}" in text
    repeated = set(first_cells(text)) & set(first_cells((LAB_SPECS / fields).read_text()))
    assert not repeated, sorted(repeated)


def test_guides_exist():
    for name in (
        "write-a-spec.md",
        "gateway.md",
        "monitoring-vm.md",
        "numa-placement.md",
        "compose-labs.md",
        "stack-editor.md",
    ):
        assert (GUIDES / name).is_file(), name
    numa = (GUIDES / "numa-placement.md").read_text()
    assert "../reference/configuration/config-file.md" in numa


ADD_A_KIND = GUIDES / "add-a-kind.md"


def test_add_a_kind_lists_every_kind_field():
    text = section(ADD_A_KIND.read_text(), "## 2. Register the kind")
    assert set(first_cells(text)) == {f.name for f in dataclasses.fields(Kind)}


def test_add_a_kind_names_existing_code():
    """Private and constant names on the page, and any name given as `name` in `file.py`."""
    text = re.sub(r"^ *```.*?^ *```$", "", ADD_A_KIND.read_text(), flags=re.M | re.S)

    def defined(name: str, sources: list[Path]) -> bool:
        return any(re.search(rf"^(def )?{name}\b", p.read_text(), re.M) for p in sources)

    package = sorted((ROOT / "olab").glob("*.py"))
    names = re.findall(r"`(_[a-z0-9_]+|_?[A-Z][A-Z_]+)`", text)
    placed = re.findall(r"`(\w+)` in `((?:olab|tests)/\w+\.py)`", text)
    assert len(set(names)) >= 8 and len(placed) >= 5, "the test reads nothing"
    for name in names:
        assert defined(name, package), f"{name} is not defined in olab/"
    for name, path in placed:
        assert defined(name, [ROOT / path]), f"{name} is not defined in {path}"


README_SECTIONS = [
    "## Quickstart",
    "## Install",
    "## Documentation",
    "## Development",
    "## License",
]


def test_readme_is_a_pointer_to_the_docs():
    text = (ROOT / "README.md").read_text()
    lines = re.sub(r"^```.*?^```$", "", text, flags=re.M | re.S).splitlines()
    assert [ln for ln in lines if ln.startswith("#")] == ["# olab", *README_SECTIONS]
    assert len(text.splitlines()) < 100
    for group in ("quickstart", "build-your-own-lab", "reference", "operations"):
        assert f"website/docs/{group}/" in text, group


def test_operations_pages_exist():
    for name in ("pin-the-version.md", "upgrade-notes.md", "known-limitations.md"):
        assert (DOCS / "operations" / name).is_file(), name
    assert "known-limitations.md" in (ROOT / "RELEASE-CHECKLIST.md").read_text()
