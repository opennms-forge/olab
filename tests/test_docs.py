# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""Guards for the user docs in website/docs: plain Markdown that names real commands."""

import contextlib
import io
import re
import shlex
from pathlib import Path

import pytest
import yaml

from olab import checks, vsphere_host
from olab.cli import _parser

ROOT = Path(__file__).parent.parent
DOCS = ROOT / "website" / "docs"


def pages() -> list[Path]:
    return sorted(DOCS.rglob("*.md"))


def fenced_blocks(path: Path, lang: str) -> list[str]:
    """The bodies of the fenced code blocks of one language."""
    return re.findall(rf"^```{lang}\n(.*?)^```$", path.read_text(), re.M | re.S)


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
    example = yaml.safe_load((ROOT / "docs" / "config.example.yml").read_text())
    blocks = [yaml.safe_load(b) for b in fenced_blocks(DOCS / "reference" / "config.md", "yaml")]
    for name, provider in example["providers"].items():
        assert any(b.get("providers", {}).get(name) == provider for b in blocks), name


def test_privilege_pages_list_what_the_checks_require():
    proxmox = (DOCS / "reference" / "proxmox-privileges.md").read_text()
    for privilege in checks.REQUIRED_PRIVILEGES | checks.GUEST_AGENT_PRIVILEGES:
        assert f"- `{privilege}`" in proxmox, privilege
    vsphere = (DOCS / "reference" / "vsphere-privileges.md").read_text()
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


def prose_lines(path: Path) -> set[str]:
    """The prose lines of a Markdown file: 60 characters or more, outside code, lists and tables."""
    text = re.sub(r"^```.*?^```$", "", path.read_text(), flags=re.M | re.S)
    lines = (line.strip() for line in text.splitlines())
    return {line for line in lines if len(line) >= 60 and not re.match(r"[-|#\d]", line)}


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
    for name in ("kvm", "proxmox", "vsphere"):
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
    # `olab web` holds its shell, and Check on the Save step needs the server after `olab prepare`.
    text = (DOCS / "quickstart" / f"{name}.md").read_text()
    step = text[text.index("## 3. Prepare the host") : text.index("## 4.")]
    assert "second shell" in step


@pytest.mark.parametrize("name", sorted(PROVIDER))
def test_quickstart_says_how_to_open_opennms(name):
    text = (DOCS / "quickstart" / f"{name}.md").read_text()
    step = text[text.index("## 4.") : text.index("## 5.")]
    assert "`admin`/`admin`" in step


def test_vsphere_quickstart_states_what_the_template_fallback_needs():
    text = (DOCS / "quickstart" / "vsphere.md").read_text()
    step = text[text.index("## 3. Prepare the host") : text.index("## 4.")]
    assert "has not completed against a real vCenter" in step
    assert "create the VM folder" in step


def test_vsphere_privileges_page_does_not_credit_olab_check():
    # The vSphere gate proves the login only. The wizard's Password step reads the privileges.
    text = (DOCS / "reference" / "vsphere-privileges.md").read_text()
    assert "olab check" not in text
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
