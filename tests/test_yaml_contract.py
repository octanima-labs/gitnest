"""Guard the documented ``--yaml`` fields (YAML schema 2).

``SECTIONS`` mirrors the YAML output reference in docs/yaml-output.md: one entry per
``##`` heading, listing the key paths that section documents. ``a.b`` is key
``b`` inside mapping ``a``; ``a[].b`` is key ``b`` in each item of list ``a``; a
list document's items are ``[]``. A ``(prefix, SECTION)`` entry embeds another
section's paths under ``prefix``.

A failing check here means a documented field was renamed, removed, or moved:
restore it, or raise ``gitnest.YAML_SCHEMA`` and record the breaking change.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from gitnest import YAML_SCHEMA, syspkg, utils
from gitnest import __main__ as cli
from gitnest.digests import ExpectedDigest, Verification
from gitnest.platforms import Platform, SelectionInputs, select_assets
from gitnest.remotes import (
    AssetInfo,
    AssetResolution,
    CommitInfo,
    DigestPlan,
    DownloadInfo,
    Github,
    ReleaseInfo,
    TagInfo,
)
from gitnest.utils import (
    AppListInfo,
    CleanInfo,
    CleanPath,
    DownloadInstallInfo,
    EnsurePathInfo,
    HandoffInfo,
    InstallInfo,
    ListItemInfo,
    OwnerListInfo,
    ProviderListInfo,
    RemovedVersionInfo,
    RepoListInfo,
    SwitchInfo,
    TagListInfo,
    UninstallInfo,
    UpdateInfo,
)

YAML_REFERENCE = Path(__file__).resolve().parents[1].joinpath("docs", "yaml-output.md")

Entry = str | tuple[str, str]

SECTIONS: dict[str, list[Entry]] = {
    "Version": ["version", "yaml_schema"],
    "Commits": ["[].sha", "[].message", "[].date"],
    "Tags": ["[].name", "[].sha", "[].url"],
    "Releases": [("[].", "Release")],
    "Release": [
        "id",
        "tag_name",
        "name",
        "url",
        "created_at",
        "published_at",
        "classification",
        "assets",
        ("assets[].", "Asset"),
    ],
    "Asset": ["name", "size", "download_url", "content_type", "label", "digest"],
    "Verification": ["status", "source", "checksum_file", "sha256"],
    "Selection inputs": ["os", "arch", "libc", "ext", "filters", "pattern", "source_url", "channel"],
    "Download": [
        "path",
        "filename",
        "tag_name",
        "source",
        "source_url",
        "size",
        "reused",
        "selection",
        ("selection.", "Selection inputs"),
        "release",
        ("release.", "Release"),
        "asset",
        ("asset.", "Asset"),
        "verification",
        ("verification.", "Verification"),
    ],
    "Dry-run report": [
        "release",
        "channel",
        "platform",
        "platform.os",
        "platform.arch",
        "platform.libc",
        "ext",
        "pattern",
        "filters",
        "result",
        "selected",
        "candidates",
        "source_url",
        "preference",
        "variant",
        "ignored_preferences",
        "preference_notes",
        "assets",
        "assets[].name",
        "assets[].label",
        "assets[].status",
        "assets[].reason",
        "digest",
        "digest.source",
        "digest.checksum_file",
        "digest.expected",
        "digest.required",
        "digest.blocked",
    ],
    "Download and install": [
        "download",
        "download.path",
        "download.filename",
        "download.tag",
        "download.source",
        "download.source_url",
        "download.size",
        "download.reused",
        "download.selection",
        ("download.selection.", "Selection inputs"),
        "download.verification",
        ("download.verification.", "Verification"),
        "install",
        ("install.", "Install result"),
        "update",
        ("update.", "Update result"),
        "handoff",
        ("handoff.", "Handoff"),
    ],
    "Install result": [
        "source_path",
        "destination",
        "extracted_paths",
        "kind",
        "executable_paths",
        "link_paths",
        "shortcut_paths",
        "notes",
        "keep_source",
        "source_removed",
        "exit_code",
        "success_verified",
        "verified",
        "programs",
        "pipx_name",
        "pipx_suffix",
        "package_name",
        "package_version",
        "package_manager",
        "venv",
        "icon_path",
        "icon_source",
        "verification",
        ("verification.", "Verification"),
    ],
    "Update result": [
        "provider",
        "owner",
        "repo",
        "new_tag",
        "install",
        ("install.", "Install result"),
        "switch",
        ("switch.", "Switch result"),
        "removed",
        ("removed[].", "Removed version"),
        "notes",
    ],
    "Switch result": [
        "provider",
        "owner",
        "repo",
        "tag",
        "install_id",
        "previous_tag",
        "previous_install_id",
        "link_paths",
        "shortcut_paths",
        "notes",
        "icon_path",
        "icon_source",
    ],
    "Uninstall result": [
        "name",
        "provider",
        "owner",
        "repo",
        "removed",
        ("removed[].", "Removed version"),
        "promoted",
        ("promoted.", "Switch result"),
        "notes",
    ],
    "Removed version": [
        "tag",
        "install_id",
        "destination",
        "keep_source",
        "removed_paths",
        "kept_paths",
        "missing_paths",
        "pipx_name",
        "metadata_removed",
        "notes",
        "handoff",
        ("handoff.", "Handoff"),
    ],
    "Handoff": ["kind", "package_manager", "package_name", "command", "installer_command", "confirm_command"],
    "App list": [
        "app_dir",
        "installed_only",
        "providers",
        "providers[].name",
        "providers[].owners[].name",
        "providers[].owners[].repos[].owner",
        "providers[].owners[].repos[].name",
        "providers[].owners[].repos[].tags[].name",
        "providers[].owners[].repos[].tags[].path",
        "providers[].owners[].repos[].tags[].items",
        ("providers[].owners[].repos[].tags[].items[].", "List item"),
    ],
    "List item": [
        "name",
        "kind",
        "path",
        "installed",
        "missing",
        "install_id",
        "source_path",
        "destination",
        "content_counts",
        "selection",
        ("selection.", "Selection inputs"),
        "package_name",
        "package_version",
        "package_manager",
        "origin",
        "active",
        "verified",
        "programs",
        "verification",
        ("verification.", "Verification"),
    ],
    "Clean result": ["dry_run", "paths", "paths[].path", "paths[].size", "freed"],
    "PATH setup": ["target_path", "changed", "already_configured", "method", "modified_path", "registry_key", "notes"],
    "Config path": ["path", "system_paths"],
}


def expand(section: str, prefix: str = "") -> Iterator[str]:
    """Yield the full key paths of ``section`` under ``prefix``."""
    for entry in SECTIONS[section]:
        if isinstance(entry, tuple):
            yield from expand(entry[1], prefix + entry[0])
        else:
            yield prefix + entry


def key_paths(value: Any, prefix: str = "") -> set[str]:
    """Return every key path of a parsed YAML document, in the notation of ``SECTIONS``."""
    paths: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            path = f"{prefix}{key}"
            paths.add(path)
            if isinstance(item, list):
                for element in item:
                    paths |= key_paths(element, f"{path}[].")
            else:
                paths |= key_paths(item, f"{path}.")
    elif isinstance(value, list):
        for element in value:
            paths |= key_paths(element, f"{prefix}[].")
    return paths


# --- fixture results ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("gitnest.platforms.detect_platform", lambda: Platform("linux", "x86_64", "gnu"))
    monkeypatch.setenv("HOME", str(tmp_path.joinpath("home")))
    monkeypatch.setenv("XDG_BIN_HOME", str(tmp_path.joinpath("bin")))
    monkeypatch.setattr("gitnest.remotes.host_package_kinds", lambda: frozenset())
    monkeypatch.setattr("gitnest.remotes.CONF", _Conf(tmp_path.joinpath("apps")))


class _Conf:
    def __init__(self, app_dir: Path) -> None:
        self._values: dict[str, object] = {"APP_DIR": app_dir}
        self._entries = tuple(SimpleNamespace(key=key) for key in self._values)

    def get(self, key: str) -> object:
        return self._values.get(key)


DIGEST = "ab" * 32
VERIFIED = Verification("verified", "forge", None, DIGEST)

SELECTION = SelectionInputs(
    os="linux", arch="x86_64", libc="gnu", ext=".tar.gz", filters=("musl",), pattern="tool-*",
    source_url="github/o/r", channel="stable",
)


def _asset(name: str = "tool.tar.gz") -> AssetInfo:
    return AssetInfo(
        id=7, name=name, size=12, download_url=f"https://example.test/{name}", content_type="application/gzip",
        created_at=None, updated_at=None, raw={}, label="Tool", digest=DIGEST,
    )


def _release() -> ReleaseInfo:
    return ReleaseInfo(
        id=42, tag_name="v1.0.0", name="Version 1", url="https://example.test/release",
        created_at="2026-07-03T00:00:00Z", published_at="2026-07-04T00:00:00Z", classification="stable",
        assets=(_asset(), _asset("tool-darwin-arm64.tar.gz")), raw={},
    )


def _download(tmp_path: Path) -> DownloadInfo:
    path = tmp_path.joinpath("apps", "github", "o", "r", "v1.0.0", "tool.tar.gz")
    release = _release()
    return DownloadInfo(
        path=path, source_url="https://example.test/tool.tar.gz", filename=path.name, tag_name="v1.0.0",
        source="asset", size=12, release=release, asset=release.assets[0], selection=SELECTION, verification=VERIFIED,
    )


def _install(tmp_path: Path) -> InstallInfo:
    destination = tmp_path.joinpath("apps", "github", "o", "r", "v1.0.0")
    return InstallInfo(
        source_path=destination.joinpath("tool.tar.gz"), destination=destination,
        extracted_paths=(destination.joinpath("tool"),), kind="archive",
        executable_paths=(destination.joinpath("tool"),), link_paths=(tmp_path.joinpath("bin", "tool"),),
        notes=("note",), source_removed=True, verification=VERIFIED,
    )


def _handoff() -> HandoffInfo:
    return HandoffInfo(
        package_manager="apt", command="sudo apt remove app && gitnest uninstall --confirm github/o/r --id x",
        confirm_command="gitnest uninstall --confirm github/o/r --id x", package_name="app",
    )


def _removed(tmp_path: Path, *, handoff: HandoffInfo | None = None) -> RemovedVersionInfo:
    return RemovedVersionInfo(
        tag="v0.9.0", install_id="x", destination=tmp_path.joinpath("apps", "github", "o", "r", "v0.9.0"),
        removed_paths=(tmp_path.joinpath("apps", "github", "o", "r", "v0.9.0"),), metadata_removed=handoff is None,
        handoff=handoff,
    )


def _switch(tmp_path: Path) -> SwitchInfo:
    return SwitchInfo(
        provider="github", owner="o", repo="r", tag="v1.0.0", install_id="y", previous_tag="v0.9.0",
        previous_install_id="x", link_paths=(tmp_path.joinpath("bin", "tool"),),
        shortcut_paths=(tmp_path.joinpath("home", "tool.desktop"),), notes=("note",),
    )


def _uninstall(tmp_path: Path, *, handoff: HandoffInfo | None = None) -> UninstallInfo:
    return UninstallInfo(
        name="o/r", provider="github", owner="o", repo="r", removed=(_removed(tmp_path, handoff=handoff),),
        promoted=_switch(tmp_path), notes=("note",),
    )


def _update(tmp_path: Path) -> UpdateInfo:
    return UpdateInfo(
        provider="github", owner="o", repo="r", new_tag="v1.0.0", install=_install(tmp_path),
        switch=_switch(tmp_path), removed=(_removed(tmp_path, handoff=_handoff()),), notes=("note",),
    )


def _resolution() -> AssetResolution:
    release = _release()
    selection = select_assets(release.assets, Platform("linux", "x86_64", "gnu"))
    plan = DigestPlan(ExpectedDigest(DIGEST, "forge"), required=False)
    return AssetResolution(release=release, inputs=SELECTION, selection=selection, digest=plan)


def _app_list(tmp_path: Path) -> AppListInfo:
    destination = tmp_path.joinpath("apps", "github", "o", "r", "v1.0.0")
    item = ListItemInfo(
        name="tool.tar.gz", kind="archive", path=destination, installed=True, install_id="x",
        source_path=destination.joinpath("tool.tar.gz"), destination=destination, content_counts={"file": 1},
        selection=SELECTION.as_record(), origin="https://example.test/tool.tar.gz", active=True, verification=VERIFIED,
    )
    tag = TagListInfo(name="v1.0.0", path=destination, items=(item,))
    repo = RepoListInfo(owner="o", name="r", tags=(tag,))
    owners = (OwnerListInfo(name="o", repos=(repo,)),)
    return AppListInfo(
        app_dir=tmp_path.joinpath("apps"), installed_only=False,
        providers=(ProviderListInfo(name="github", owners=owners),),
    )


def _run(monkeypatch, capsys, argv: list[str], patches: dict[tuple[object, str], object]) -> Any:
    for (target, name), value in patches.items():
        monkeypatch.setattr(target, name, value)
    cli.main(argv)
    return yaml.safe_load(capsys.readouterr().out)


def _returning(value: object) -> Callable[..., object]:
    return lambda *args, **kwargs: value


# Each case: (section, argv, patches built from tmp_path). Several cases of a section are checked together.
CASES: list[tuple[str, list[str], Callable[[Path], dict[tuple[object, str], object]]]] = [
    ("Version", ["--yaml", "--version"], lambda tmp: {}),
    (
        "Commits",
        ["track", "--yaml", "--repo", "github/o/r", "abc"],
        lambda tmp: {(Github, "track_commit"): _returning([CommitInfo(sha="abc", message="m", date="d")])},
    ),
    (
        "Tags",
        ["tag", "--yaml", "list", "github/o/r"],
        lambda tmp: {(Github, "list_tags"): _returning([TagInfo(name="v1", sha="abc", url="u", raw={})])},
    ),
    ("Releases", ["release", "--yaml", "list", "github/o/r"], lambda tmp: {(Github, "list_releases"): _returning([_release()])}),
    ("Download", ["download", "--yaml", "github/o/r"], lambda tmp: {(Github, "download_asset"): _returning(_download(tmp))}),
    (
        "Dry-run report",
        ["download", "--yaml", "--dry-run", "github/o/r"],
        lambda tmp: {(Github, "resolve_asset"): _returning(_resolution())},
    ),
    (
        "Dry-run report",
        ["install", "--yaml", "-D", "--dry-run", "github/o/r"],
        lambda tmp: {(cli, "resolve_install_url"): _returning(_resolution())},
    ),
    (
        "Download and install",
        ["install", "--yaml", "-D", "github/o/r"],
        lambda tmp: {(cli, "install_from_url"): _returning(DownloadInstallInfo(_download(tmp), install=_install(tmp)))},
    ),
    (
        "Download and install",
        ["install", "--yaml", "--update", "-D", "github/o/r"],
        lambda tmp: {(cli, "install_from_url"): _returning(DownloadInstallInfo(_download(tmp), update=_update(tmp)))},
    ),
    (
        "Download and install",
        ["install", "--yaml", "-D", "github/o/r/.deb"],
        lambda tmp: {(cli, "install_from_url"): _returning(DownloadInstallInfo(_download(tmp), handoff=_handoff()))},
    ),
    ("Install result", ["install", "--yaml", "tool.tar.gz"], lambda tmp: {(cli, "install"): _returning(_install(tmp))}),
    (
        "Install result",
        ["install", "--yaml", "--confirm", "app.deb"],
        lambda tmp: {(cli, "confirm_system_package"): _returning(_install(tmp))},
    ),
    (
        "Update result",
        ["install", "--yaml", "--update", "tool.tar.gz"],
        lambda tmp: {(cli, "install"): _returning(_update(tmp))},
    ),
    ("Switch result", ["switch", "--yaml", "o/r", "v1.0.0"], lambda tmp: {(cli, "switch"): _returning(_switch(tmp))}),
    ("Uninstall result", ["uninstall", "--yaml", "o/r"], lambda tmp: {(cli, "uninstall"): _returning(_uninstall(tmp))}),
    (
        "Uninstall result",
        ["uninstall", "--yaml", "o/r"],
        lambda tmp: {(cli, "uninstall"): _returning(_uninstall(tmp, handoff=_handoff()))},
    ),
    ("App list", ["list", "--yaml"], lambda tmp: {(cli, "list_apps"): _returning(_app_list(tmp))}),
    (
        "Clean result",
        ["clean", "--yaml", "--dry-run"],
        lambda tmp: {
            (cli, "clean_downloads"): _returning(
                CleanInfo(dry_run=True, paths=(CleanPath(tmp.joinpath("apps", "github", "o", "r", "v0.9.0"), 12),))
            )
        },
    ),
    (
        "PATH setup",
        ["ensurepath", "--yaml"],
        lambda tmp: {
            (cli, "ensure_path"): _returning(
                EnsurePathInfo(target_path=tmp.joinpath("bin"), changed=True, already_configured=False, method="shell_file")
            )
        },
    ),
    (
        "Config path",
        ["config", "--yaml"],
        lambda tmp: {
            (cli, "CONF"): SimpleNamespace(
                edit_file=_returning(None), path=tmp.joinpath("conf.yaml"), system_paths=()
            )
        },
    ),
]


# --- contract checks ---------------------------------------------------------------


def test_schema_number_is_two() -> None:
    assert YAML_SCHEMA == 2


@pytest.mark.parametrize("section", sorted({case[0] for case in CASES}))
def test_documented_paths_appear_in_the_documents(section, monkeypatch, capsys, tmp_path) -> None:
    found: set[str] = set()
    for name, argv, patches in CASES:
        if name == section:
            found |= key_paths(_run(monkeypatch, capsys, argv, patches(tmp_path)))
    missing = sorted(set(expand(section)) - found)
    assert not missing, f"Documented {section} fields missing from the YAML output: {missing}"


def test_every_section_has_a_document_case() -> None:
    embedded = {entry[1] for entries in SECTIONS.values() for entry in entries if isinstance(entry, tuple)}
    standalone = {case[0] for case in CASES}
    assert set(SECTIONS) == standalone | embedded


def _yaml_reference() -> str:
    return YAML_REFERENCE.read_text(encoding="utf-8")


def _reference_sections() -> dict[str, str]:
    parts = re.split(r"^## (.+)$", _yaml_reference(), flags=re.MULTILINE)
    return {heading.strip(): body for heading, body in zip(parts[1::2], parts[2::2], strict=True)}


def test_reference_documents_every_contract_path() -> None:
    sections = _reference_sections()
    problems: list[str] = []
    for name, entries in SECTIONS.items():
        if name not in sections:
            problems.append(f"missing ## {name}")
            continue
        body = sections[name]
        for entry in entries:
            if isinstance(entry, tuple):
                prefix, target = entry
                if f"[{target}]" not in body:
                    problems.append(f"{name}: no link to {target} for {prefix}")
            elif f"`{entry}`" not in body:
                problems.append(f"{name}: `{entry}`")
    assert not problems, problems


def test_reference_states_the_schema_number() -> None:
    reference = _yaml_reference()
    assert f"YAML schema {YAML_SCHEMA}" in reference
    assert "gitnest --yaml --version" in reference


# --- outcomes ----------------------------------------------------------------------


def test_icon_fields_are_null_without_an_icon(monkeypatch, capsys, tmp_path) -> None:
    install = _run(monkeypatch, capsys, ["install", "--yaml", "tool.tar.gz"], {(cli, "install"): _returning(_install(tmp_path))})
    switched = _run(monkeypatch, capsys, ["switch", "--yaml", "o/r", "v1.0.0"], {(cli, "switch"): _returning(_switch(tmp_path))})
    version = _run(monkeypatch, capsys, ["--yaml", "--version"], {})

    assert (install["icon_path"], install["icon_source"]) == (None, None)
    assert (switched["icon_path"], switched["icon_source"]) == (None, None)
    assert version["yaml_schema"] == 2


def test_icon_fields_name_the_icon_and_its_source(monkeypatch, capsys, tmp_path) -> None:
    info = _install(tmp_path)
    icon = info.destination.joinpath(".gitnest-icon.png")
    with_icon = InstallInfo(**{**info.__dict__, "icon_path": icon, "icon_source": "appimage"})

    payload = _run(monkeypatch, capsys, ["install", "--yaml", "tool.tar.gz"], {(cli, "install"): _returning(with_icon)})

    assert (payload["icon_path"], payload["icon_source"]) == (str(icon), "appimage")
    assert payload["icon_path"].startswith(payload["destination"])


def test_failed_uninstall_leaves_stdout_empty(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setattr(utils, "CONF", _Conf(tmp_path.joinpath("apps")))

    with pytest.raises(SystemExit) as exc:
        cli.main(["uninstall", "--yaml", "github/o/missing"])

    captured = capsys.readouterr()
    assert exc.value.code == 1
    assert captured.out == ""
    assert "github/o/missing" in captured.err


def test_install_handoff_is_a_success_without_install(monkeypatch, capsys, tmp_path) -> None:
    info = DownloadInstallInfo(_download(tmp_path), handoff=_handoff())
    monkeypatch.setattr(cli, "install_from_url", _returning(info))

    cli.main(["install", "--yaml", "-D", "github/o/r"])  # returns: exit status 0

    payload = yaml.safe_load(capsys.readouterr().out)
    assert "handoff" in payload
    assert "install" not in payload
    assert "update" not in payload


def test_uninstall_handoff_yaml_from_a_real_record(monkeypatch, capsys, tmp_path) -> None:
    app_dir = tmp_path.joinpath("apps")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(syspkg, "detect_linux_family", lambda: "debian")
    monkeypatch.setattr(syspkg, "read_package", lambda path: syspkg.PackageInfo("app", "1.2.0", "amd64", ".deb"))
    monkeypatch.setattr(syspkg, "installed_versions", lambda name, kind: ("1.2.0",))
    package = app_dir.joinpath("github", "o", "r", "v1.2.0", "app_1.2.0_amd64.deb")
    package.parent.mkdir(parents=True)
    package.write_bytes(b"deb")
    utils.confirm_system_package(package)
    record_id = _record_id(app_dir)

    cli.main(["uninstall", "--yaml", "github/o/r"])

    payload = yaml.safe_load(capsys.readouterr().out)
    confirm = f"gitnest uninstall --confirm github/o/r --id {shlex.quote(record_id)}"
    [removed] = payload["removed"]
    assert removed["handoff"] == {
        "kind": "system_package",
        "package_manager": "apt",
        "command": f"sudo apt remove app && {confirm}",
        "confirm_command": confirm,
        "package_name": "app",
        "installer_command": None,
    }
    assert "handoff_command" not in removed
    assert removed["metadata_removed"] is False
    assert (payload["provider"], payload["owner"], payload["repo"], removed["tag"]) == ("github", "o", "r", "v1.2.0")
    assert removed["install_id"] == record_id
    assert payload["promoted"] is None


def _record_id(app_dir: Path) -> str:
    metadata = yaml.safe_load(app_dir.joinpath("installs.yaml").read_text())
    [record] = metadata["repos"]["github/o/r"]["installs"]
    return str(record["id"])


def test_name_only_link_reports_the_resolved_executable(monkeypatch, capsys, tmp_path) -> None:
    app_dir = tmp_path.joinpath("apps")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils.sys, "platform", "linux")

    def install_yaml(repo: str, link: str) -> dict[str, Any]:
        appimage = app_dir.joinpath("github", "o", repo, "v1.0.0", f"{repo.title()}-1.0.0.AppImage")
        appimage.parent.mkdir(parents=True)
        appimage.write_bytes(b"appimage")
        cli.main(["install", "--yaml", "-l", link, str(appimage)])
        return yaml.safe_load(capsys.readouterr().out)

    name_only = install_yaml("joplin", "joplin")
    with_path = install_yaml("other", "other:Other-1.0.0.AppImage")

    executable = app_dir.joinpath("github", "o", "joplin", "v1.0.0", "Joplin-1.0.0.AppImage").resolve()
    assert name_only["executable_paths"] == [str(executable)]
    assert name_only["link_paths"] == [str(tmp_path.joinpath("bin", "joplin"))]
    assert key_paths(name_only) == key_paths(with_path)
