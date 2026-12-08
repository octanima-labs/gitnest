"""Installed versions of one app: side-by-side installs, switching, updates, retention, and promotion."""

from __future__ import annotations

import io
import os
import types
import zipfile
from pathlib import Path

import pytest
import yaml

from gitnest import (
    install,
    list_apps,
    platforms,
    remotes,
    switch,
    uninstall,
    update,
    utils,
)
from gitnest.platforms import Platform

REPO = "github/acme/tool"


class _Conf:
    def __init__(self, app_dir: Path, **values: object) -> None:
        self.app_dir = app_dir
        self.values = values
        self._entries = [types.SimpleNamespace(key=key) for key in values]

    def get(self, key: str) -> object:
        if key == "APP_DIR":
            return self.app_dir
        return self.values.get(key)


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def app_dir(monkeypatch, tmp_path) -> Path:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(remotes, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_BIN_HOME", str(tmp_path / "bin"))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setattr(platforms, "detect_platform", lambda: Platform("linux", "x86_64", "gnu"))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    return app_dir


def _keep(monkeypatch, app_dir: Path, value: object) -> None:
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir, KEEP_VERSIONS=value))


def _archive(app_dir: Path, tag: str, files: dict[str, bytes] | None = None) -> Path:
    path = app_dir / "github" / "acme" / "tool" / tag / "tool.zip"
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in (files or {"tool/bin/tool": f"#!/bin/sh\necho {tag}\n".encode()}).items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o755 << 16
            archive.writestr(info, content)
    return path


def _destination(app_dir: Path, tag: str) -> Path:
    return app_dir / "github" / "acme" / "tool" / tag


def _link(tmp_path: Path, name: str = "tool") -> Path:
    return tmp_path / "bin" / name


def _desktop(tmp_path: Path, name: str = "tool") -> Path:
    return tmp_path / "home" / ".local" / "share" / "applications" / f"gitnest-{name}.desktop"


def _records(app_dir: Path) -> list[dict]:
    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    return metadata["repos"].get(REPO, {}).get("installs", [])


def _record(app_dir: Path, tag: str) -> dict:
    return next(record for record in _records(app_dir) if record["tag"] == tag)


def _install_active(app_dir: Path, tag: str = "v1") -> None:
    install(_archive(app_dir, tag), links=(("tool", "bin/tool"),))


def _runs(tmp_path: Path, app_dir: Path, tag: str, name: str = "tool") -> bool:
    executable = _destination(app_dir, tag) / "bin" / "tool"
    return _link(tmp_path, name).resolve() == executable and f'Exec="{executable}"' in _desktop(tmp_path, name).read_text()


def _active_tags(installed: bool = True) -> list[str]:
    listing = list_apps(installed=installed)
    return [
        item.name
        for provider in listing.providers
        for owner in provider.owners
        for repo in owner.repos
        for tag in repo.tags
        for item in tag.items
        if item.active
    ]


# --- side-by-side installs ------------------------------------------------------


def test_another_version_installs_inactive_without_questions(app_dir, tmp_path, monkeypatch) -> None:
    _install_active(app_dir, "v1")
    monkeypatch.setattr("sys.stdin", _TTY(""))  # a question would hit EOF

    info = install(_archive(app_dir, "v2"))

    assert info.link_paths == ()
    assert any(f"gitnest switch {REPO} v2" in note for note in info.notes)
    assert _runs(tmp_path, app_dir, "v1")
    assert _active_tags() == ["v1"]
    assert _record(app_dir, "v2")["link_paths"] == []


def test_explicit_links_still_create_launchers_side_by_side(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")

    info = install(_archive(app_dir, "v2"), links=(("tool2", "bin/tool"),))

    assert info.link_paths == (_link(tmp_path, "tool2"),)
    assert sorted(_active_tags()) == ["v1", "v2"]


def test_list_marks_only_versions_with_launchers_as_active(app_dir) -> None:
    install(_archive(app_dir, "v1"), no_links=True)

    assert _active_tags() == []
    items = list_apps().providers[0].owners[0].repos[0].tags[0].items
    assert [(item.installed, item.active) for item in items] == [(False, False), (True, False)]


# --- switching ------------------------------------------------------------------


def test_switch_moves_launchers_and_back(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2"))

    info = switch("tool", "v2")

    assert (info.tag, info.previous_tag) == ("v2", "v1")
    assert info.link_paths == (_link(tmp_path),)
    assert info.shortcut_paths == (_desktop(tmp_path),)
    assert _runs(tmp_path, app_dir, "v2")
    assert _record(app_dir, "v1")["link_paths"] == []
    assert _record(app_dir, "v2")["link_paths"] == [str(_link(tmp_path))]
    assert _destination(app_dir, "v1").joinpath("bin", "tool").exists()

    switch(REPO, "v1")

    assert _runs(tmp_path, app_dir, "v1")
    assert _active_tags() == ["v1"]


def test_switch_to_the_active_version_changes_nothing(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    before = _records(app_dir)

    info = switch("tool", "v1")

    assert info.previous_tag is None
    assert info.notes == (f"{REPO} v1 is already active.",)
    assert _records(app_dir) == before


def test_switch_fails_without_changes_when_the_executable_is_missing(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2", {"tool/other/run": b"#!/bin/sh\n"}))
    before = _records(app_dir)

    with pytest.raises(ValueError, match="has no bin/tool"):
        switch("tool", "v2")

    assert _runs(tmp_path, app_dir, "v1")
    assert _records(app_dir) == before


def test_switch_fails_on_a_launcher_another_tool_replaced(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2"))
    link = _link(tmp_path)
    link.unlink()
    link.write_text("other tool")

    with pytest.raises(FileExistsError, match="not a launcher of github/acme/tool"):
        switch("tool", "v2")

    assert link.read_text() == "other tool"
    assert _record(app_dir, "v1")["link_paths"] == [str(link)]


def test_switch_rejects_kinds_that_cannot_switch(app_dir) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2"))
    metadata_path = app_dir / "installs.yaml"
    metadata = yaml.safe_load(metadata_path.read_text())
    metadata["repos"][REPO]["installs"][1]["kind"] = "pipx"
    metadata_path.write_text(yaml.safe_dump(metadata, sort_keys=False))

    with pytest.raises(ValueError, match="pipx install, which cannot switch versions"):
        switch("tool", "v2")


def test_switch_with_explicit_links_replaces_the_previous_launchers(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2"))

    info = switch("tool", "v2", links=(("other", "bin/tool"),))

    assert info.link_paths == (_link(tmp_path, "other"),)
    assert not _link(tmp_path).is_symlink()
    assert not _desktop(tmp_path).exists()
    assert _runs(tmp_path, app_dir, "v2", "other")


def test_switch_without_an_active_version_needs_launcher_names(app_dir, tmp_path) -> None:
    install(_archive(app_dir, "v1"), no_links=True)
    install(_archive(app_dir, "v2"), no_links=True)

    with pytest.raises(ValueError, match="-l NAME:PATH"):
        switch("tool", "v2")

    asked: list[tuple[Path, tuple[Path, ...], str]] = []

    def choose(destination: Path, candidates, repo: str):
        asked.append((destination, tuple(candidates), repo))
        return [("tool", candidates[0])]

    info = switch("tool", "v2", choose_links=choose)

    assert asked == [(_destination(app_dir, "v2"), (_destination(app_dir, "v2") / "bin" / "tool",), "tool")]
    assert info.previous_tag is None
    assert _runs(tmp_path, app_dir, "v2")


def test_switch_maps_versioned_appimage_names(app_dir, tmp_path) -> None:
    context = {"untrusted": True, "provider": "github", "owner": "acme", "repo": "tool"}
    first = tmp_path / "app-1.2.AppImage"
    first.write_bytes(b"1.2")
    install(first, tag="1.2", links=(("app", "app-1.2.AppImage"),), **context)
    second = tmp_path / "app-1.1.AppImage"
    second.write_bytes(b"1.1")
    install(second, tag="1.1", **context)

    switch("tool", "1.1")

    assert _link(tmp_path, "app").resolve() == _destination(app_dir, "1.1") / "app-1.1.AppImage"
    # The inactive AppImage keeps its installed file on record, so it can switch back.
    assert _record(app_dir, "1.2")["executable_paths"] == [str(_destination(app_dir, "1.2") / "app-1.2.AppImage")]
    switch("tool", "1.2")
    assert _link(tmp_path, "app").resolve() == _destination(app_dir, "1.2") / "app-1.2.AppImage"


def test_switch_collapses_several_active_versions(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2"), links=(("tool2", "bin/tool"),))

    info = switch("tool", "v2")

    assert sorted(path.name for path in info.link_paths) == ["tool", "tool2"]
    assert _runs(tmp_path, app_dir, "v2", "tool")
    assert _runs(tmp_path, app_dir, "v2", "tool2")
    assert _active_tags() == ["v2"]


def test_interrupted_switch_is_reported_and_rerunning_completes_it(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2"))
    # A switch interrupted after retargeting the launcher, before saving the records.
    link = _link(tmp_path)
    temporary = link.with_name(".tool.tmp")
    temporary.symlink_to(_destination(app_dir, "v2") / "bin" / "tool")
    os.replace(temporary, link)

    notes = list_apps().notes

    assert len(notes) == 1
    assert f"gitnest switch {REPO} v2" in notes[0]
    assert _record(app_dir, "v1")["link_paths"] == [str(link)]

    switch("tool", "v2")

    assert _record(app_dir, "v2")["link_paths"] == [str(link)]
    assert _runs(tmp_path, app_dir, "v2")
    assert list_apps().notes == ()


# --- updates --------------------------------------------------------------------


def test_failed_switch_removes_the_new_version_and_keeps_the_old_one_active(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    new_archive = _archive(app_dir, "v2", {"tool/other/run": b"#!/bin/sh\n"})

    with pytest.raises(ValueError, match="has no bin/tool"):
        update(new_archive)

    assert [record["tag"] for record in _records(app_dir)] == ["v1"]
    assert _runs(tmp_path, app_dir, "v1")
    assert new_archive.exists()
    assert sorted(path.name for path in _destination(app_dir, "v2").iterdir()) == ["tool.zip"]


def test_update_with_no_links_installs_the_new_version_inactive(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")

    result = update(_archive(app_dir, "v2"), no_links=True)

    assert result.switch is None
    assert any(f"gitnest switch {REPO} v2" in note for note in result.notes)
    assert _runs(tmp_path, app_dir, "v1")


def test_update_to_an_installed_inactive_version_suggests_switch(app_dir) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2"))
    (_destination(app_dir, "v2") / "again.zip").write_bytes(b"zip")

    with pytest.raises(ValueError, match=f"already installed: v2. It is not active; run gitnest switch {REPO} v2"):
        update(_destination(app_dir, "v2") / "again.zip")


# --- retention ------------------------------------------------------------------


def test_default_retention_keeps_three_versions(app_dir, tmp_path, monkeypatch) -> None:
    _keep(monkeypatch, app_dir, 3)
    _install_active(app_dir, "v1")
    update(_archive(app_dir, "v2"))
    update(_archive(app_dir, "v3"))

    result = update(_archive(app_dir, "v4"))

    assert [item.tag for item in result.removed] == ["v1"]
    assert [record["tag"] for record in _records(app_dir)] == ["v2", "v3", "v4"]
    assert not _destination(app_dir, "v1").exists()
    assert _runs(tmp_path, app_dir, "v4")


def test_retention_never_removes_the_active_version(app_dir, tmp_path, monkeypatch) -> None:
    _keep(monkeypatch, app_dir, 2)
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2"))

    info = install(_archive(app_dir, "v3"))

    assert [record["tag"] for record in _records(app_dir)] == ["v1", "v3"]
    assert f"Removed {REPO} v2 to keep 2 versions (KEEP_VERSIONS)." in info.notes
    assert _runs(tmp_path, app_dir, "v1")


def test_keeping_one_version_removes_the_old_one_after_the_switch(app_dir, tmp_path, monkeypatch) -> None:
    _keep(monkeypatch, app_dir, 1)
    _install_active(app_dir, "v1")

    result = update(_archive(app_dir, "v2"))

    assert result.switch is not None and result.switch.previous_tag == "v1"
    assert [item.tag for item in result.removed] == ["v1"]
    assert [record["tag"] for record in _records(app_dir)] == ["v2"]
    assert _runs(tmp_path, app_dir, "v2")


def test_no_limit_keeps_every_version(app_dir, monkeypatch) -> None:
    _keep(monkeypatch, app_dir, None)
    _install_active(app_dir, "v1")
    for tag in ("v2", "v3", "v4", "v5"):
        update(_archive(app_dir, tag))

    assert len(_records(app_dir)) == 5


def test_retention_ignores_kinds_that_cannot_switch(app_dir, monkeypatch) -> None:
    install(_archive(app_dir, "v1"), no_links=True)
    metadata_path = app_dir / "installs.yaml"
    metadata = yaml.safe_load(metadata_path.read_text())
    metadata["repos"][REPO]["installs"][0]["kind"] = "pipx"
    metadata_path.write_text(yaml.safe_dump(metadata, sort_keys=False))
    _keep(monkeypatch, app_dir, 1)

    install(_archive(app_dir, "v2"), no_links=True)

    assert [record["tag"] for record in _records(app_dir)] == ["v1", "v2"]


@pytest.mark.parametrize("value", [0, "3"])
def test_invalid_keep_versions_fails_before_anything_changes(app_dir, monkeypatch, value) -> None:
    _keep(monkeypatch, app_dir, value)
    archive = _archive(app_dir, "v1")

    with pytest.raises(ValueError, match="KEEP_VERSIONS"):
        install(archive, no_links=True)

    assert archive.exists()
    assert not (app_dir / "installs.yaml").exists()


# --- promotion ------------------------------------------------------------------


def test_uninstalling_the_active_version_promotes_the_newest_remaining(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v8")
    update(_archive(app_dir, "v9"))
    update(_archive(app_dir, "v10"))

    result = uninstall("tool", tag="v10")

    assert [item.tag for item in result.removed] == ["v10"]
    assert result.promoted is not None
    assert (result.promoted.tag, result.promoted.previous_tag) == ("v9", "v10")
    assert _runs(tmp_path, app_dir, "v9")
    assert not _destination(app_dir, "v10").exists()


def test_uninstall_succeeds_without_an_active_version_when_promotion_fails(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2", {"tool/other/run": b"#!/bin/sh\n"}))

    result = uninstall("tool", tag="v1")

    assert result.promoted is None
    assert any("No version of github/acme/tool is active now" in note and "gitnest switch" in note for note in result.notes)
    assert not _link(tmp_path).is_symlink()
    assert [record["tag"] for record in _records(app_dir)] == ["v2"]
    assert _active_tags() == []


def test_uninstalling_an_inactive_version_leaves_the_launchers_alone(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2"))

    result = uninstall("tool", tag="v2")

    assert result.promoted is None
    assert _runs(tmp_path, app_dir, "v1")


def test_nothing_is_promoted_while_another_version_stays_active(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    install(_archive(app_dir, "v2"), links=(("tool-new", "bin/tool"),))

    result = uninstall("tool", tag="v1")

    assert result.promoted is None
    assert result.notes == ()
    assert not _link(tmp_path).is_symlink()
    assert _runs(tmp_path, app_dir, "v2", "tool-new")


# --- name-only links ----------------------------------------------------------------


_APPIMAGE = {"untrusted": True, "provider": "github", "owner": "acme", "repo": "tool"}


def _appimage(tmp_path: Path, version: str) -> Path:
    path = tmp_path.joinpath(f"Joplin-{version}.AppImage")
    path.write_bytes(version.encode())
    return path


def test_update_moves_a_name_only_launcher_to_the_new_appimage(app_dir, tmp_path) -> None:
    install(_appimage(tmp_path, "3.6.0"), tag="v3.6.0", links=(("joplin", None),), **_APPIMAGE)

    result = update(_appimage(tmp_path, "3.7.24"), new_tag="v3.7.24", **_APPIMAGE)

    new_file = _destination(app_dir, "v3.7.24").joinpath("Joplin-3.7.24.AppImage")
    assert result.switch is not None
    assert _link(tmp_path, "joplin").resolve() == new_file
    assert _record(app_dir, "v3.7.24")["link_paths"] == [str(_link(tmp_path, "joplin"))]
    assert _record(app_dir, "v3.6.0")["link_paths"] == []


def test_update_resolves_a_name_only_link_in_the_new_version(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")
    new_layout = {"tool/libexec/tool": b"#!/bin/sh\n", "tool/lib/plugin.so": b"\x7fELF"}

    update(_archive(app_dir, "v2", new_layout), links=(("tool", None),))

    assert _link(tmp_path).resolve() == _destination(app_dir, "v2").joinpath("libexec", "tool")


def test_switch_with_a_name_only_link_activates_an_appimage(app_dir, tmp_path) -> None:
    install(_appimage(tmp_path, "3.6.0"), tag="v3.6.0", no_links=True, **_APPIMAGE)
    install(_appimage(tmp_path, "3.7.24"), tag="v3.7.24", no_links=True, **_APPIMAGE)

    info = switch("tool", "v3.7.24", links=(("joplin", None),))

    new_file = _destination(app_dir, "v3.7.24").joinpath("Joplin-3.7.24.AppImage")
    assert info.link_paths == (_link(tmp_path, "joplin"),)
    assert _link(tmp_path, "joplin").resolve() == new_file
    assert f'Exec="{new_file}"' in _desktop(tmp_path, "joplin").read_text()
    assert _active_tags() == ["v3.7.24"]


def test_ambiguous_name_only_switch_changes_nothing(app_dir, tmp_path) -> None:
    files = {"tool/bin/a": b"#!/bin/sh\n", "tool/bin/b": b"#!/bin/sh\n"}
    install(_archive(app_dir, "v1", files), no_links=True)
    install(_archive(app_dir, "v2", files), no_links=True)
    before = (app_dir / "installs.yaml").read_text()

    with pytest.raises(ValueError, match=r"launcher 'tool'.*bin/a, bin/b\. Use --link NAME:PATH"):
        switch("tool", "v2", links=(("tool", None),))

    assert (app_dir / "installs.yaml").read_text() == before
    assert not _link(tmp_path).exists()
    assert not _desktop(tmp_path).exists()


def test_switch_without_launchers_suggests_both_link_forms(app_dir) -> None:
    install(_archive(app_dir, "v1"), no_links=True)

    with pytest.raises(ValueError, match=r"Pass -l NAME or -l NAME:PATH"):
        switch("tool", "v1")


# --- shortcut icons ----------------------------------------------------------------

PNG = utils.PNG_SIGNATURE + b"png"


def _icon_archive(app_dir: Path, tag: str) -> Path:
    """An archive shipping one hicolor icon whose content names the tag."""
    return _archive(
        app_dir,
        tag,
        {
            "tool/bin/tool": f"#!/bin/sh\necho {tag}\n".encode(),
            "tool/share/icons/hicolor/48x48/apps/tool.png": PNG + tag.encode(),
            "tool/share/tool.svg": b"<svg/>",
        },
    )


def _hicolor(app_dir: Path, tag: str) -> Path:
    return _destination(app_dir, tag).joinpath("share", "icons", "hicolor", "48x48", "apps", "tool.png")


def _shortcut_icon(tmp_path: Path) -> str | None:
    lines = [line for line in _desktop(tmp_path).read_text().splitlines() if line.startswith("Icon=")]
    return lines[0].removeprefix("Icon=") if lines else None


def test_update_moves_the_shortcut_to_the_new_versions_icon(app_dir, tmp_path) -> None:
    install(_icon_archive(app_dir, "v1"), links=(("tool", "bin/tool"),))
    assert _shortcut_icon(tmp_path) == str(_hicolor(app_dir, "v1"))

    result = update(_icon_archive(app_dir, "v2"))

    assert result.switch is not None
    assert (result.switch.icon_path, result.switch.icon_source) == (_hicolor(app_dir, "v2"), "archive")
    assert _shortcut_icon(tmp_path) == str(_hicolor(app_dir, "v2"))
    assert _record(app_dir, "v2")["icon_path"] == str(_hicolor(app_dir, "v2"))
    assert _runs(tmp_path, app_dir, "v2")


def test_update_keeps_an_icon_set_with_the_option(app_dir, tmp_path) -> None:
    image = tmp_path / "custom.png"
    image.write_bytes(PNG + b"custom")
    install(_icon_archive(app_dir, "v1"), links=(("tool", "bin/tool"),), icon=image)

    result = update(_icon_archive(app_dir, "v2"))

    copy = _destination(app_dir, "v2").joinpath(".gitnest-icon.png")
    assert result.switch is not None
    assert (result.switch.icon_path, result.switch.icon_source) == (copy, "option")
    assert copy.read_bytes() == PNG + b"custom"
    assert _shortcut_icon(tmp_path) == str(copy)


def test_switch_uses_each_versions_icon_and_none_for_older_records(app_dir, tmp_path) -> None:
    install(_icon_archive(app_dir, "v1"), links=(("tool", "bin/tool"),))
    update(_icon_archive(app_dir, "v2"))

    switch("tool", "v1")
    assert _shortcut_icon(tmp_path) == str(_hicolor(app_dir, "v1"))

    # A record written before gitnest recorded icons has none of the keys.
    metadata_file = app_dir / "installs.yaml"
    metadata = yaml.safe_load(metadata_file.read_text())
    for record in metadata["repos"][REPO]["installs"]:
        if record["tag"] == "v2":
            for key in ("icon_path", "icon_source", "startup_wm_class", "categories"):
                del record[key]
    metadata_file.write_text(yaml.safe_dump(metadata, sort_keys=False))

    info = switch("tool", "v2")

    assert info.icon_path is None
    assert _shortcut_icon(tmp_path) is None
    assert _runs(tmp_path, app_dir, "v2")


def test_switch_icon_rewrites_the_active_versions_shortcut(app_dir, tmp_path) -> None:
    _install_active(app_dir, "v1")  # no icon in this archive
    destination = _destination(app_dir, "v1")
    destination.joinpath("share").mkdir()
    destination.joinpath("share", "tool.svg").write_bytes(b"<svg/>")
    before = {key: value for key, value in _record(app_dir, "v1").items() if not key.startswith(("icon", "startup", "categ"))}

    info = switch("tool", "v1", icon="share/tool.svg")

    icon = destination.joinpath("share", "tool.svg")
    assert (info.icon_path, info.icon_source) == (icon, "option")
    assert _shortcut_icon(tmp_path) == str(icon)
    assert _runs(tmp_path, app_dir, "v1")
    record = _record(app_dir, "v1")
    assert (record["icon_path"], record["icon_source"]) == (str(icon), "option")
    assert {key: value for key, value in record.items() if not key.startswith(("icon", "startup", "categ"))} == before


def test_switch_with_an_invalid_icon_changes_nothing(app_dir, tmp_path) -> None:
    install(_icon_archive(app_dir, "v1"), links=(("tool", "bin/tool"),))
    install(_icon_archive(app_dir, "v2"))
    before = _records(app_dir)

    with pytest.raises(ValueError, match="Icon file not found"):
        switch("tool", "v2", icon="share/missing.svg")

    assert _records(app_dir) == before
    assert _runs(tmp_path, app_dir, "v1")


@pytest.mark.parametrize("keep_source", [False, True])
def test_uninstall_removes_the_stored_icon_with_the_version(app_dir, tmp_path, keep_source) -> None:
    image = tmp_path / "custom.png"
    image.write_bytes(PNG)
    install(_archive(app_dir, "v1"), links=(("tool", "bin/tool"),), icon=image)
    copy = _destination(app_dir, "v1").joinpath(".gitnest-icon.png")
    assert copy.exists()

    uninstall("tool", keep_source=keep_source)

    assert copy.exists() is keep_source
    assert not _desktop(tmp_path).exists()
