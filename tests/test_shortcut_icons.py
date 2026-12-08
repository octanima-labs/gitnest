"""Icons and window metadata of Linux user-menu shortcuts: AppImages, archives, and ``--icon``."""

from __future__ import annotations

import base64
import io
import json
import sys
import types
import zipfile
from pathlib import Path

import pytest
import yaml

from gitnest import __main__ as cli
from gitnest import install, platforms, remotes, utils
from gitnest.platforms import Platform

PNG = utils.PNG_SIGNATURE + b"png data"
SVG = b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg"/>\n'
JOPLIN_ENTRY = (
    b"[Desktop Entry]\nName=Joplin\nExec=AppRun --no-sandbox %U\nIcon=joplin\n"
    b"StartupWMClass=Joplin\nCategories=Office;\nMimeType=x-scheme-handler/joplin;\n"
)


class _Conf:
    def __init__(self, app_dir: Path) -> None:
        self.app_dir = app_dir
        self._entries: list[types.SimpleNamespace] = []

    def get(self, key: str) -> object:
        return self.app_dir if key == "APP_DIR" else None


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


def _destination(app_dir: Path, tag: str = "v1.0.0") -> Path:
    return app_dir.joinpath("github", "acme", "tool", tag)


def _desktop(tmp_path: Path, name: str = "tool") -> Path:
    return tmp_path.joinpath("home", ".local", "share", "applications", f"gitnest-{name}.desktop")


def _record(app_dir: Path) -> dict:
    metadata = yaml.safe_load(app_dir.joinpath("installs.yaml").read_text())
    [record] = metadata["repos"]["github/acme/tool"]["installs"]
    return record


# --- AppImages ---------------------------------------------------------------------

RUNTIME = """#!{python} -I
import base64, fnmatch, json, os, sys, time
SPEC = json.loads({spec!r})
with open(SPEC["log"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
time.sleep(SPEC["sleep"])
if SPEC["exit"]:
    sys.exit(SPEC["exit"])
pattern = sys.argv[2]


def matches(path):
    # The runtime matches with FNM_PATHNAME: a pattern without "/" only reaches root entries.
    return fnmatch.fnmatchcase(path, pattern) and ("/" in pattern or "/" not in path)


def target(path):
    full = os.path.join("squashfs-root", path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    return full


for path, data in SPEC["files"].items():
    if matches(path):
        with open(target(path), "wb") as file:
            file.write(base64.b64decode(data))
for path, link in SPEC["links"].items():
    if matches(path) and not os.path.lexists(target(path)):
        os.symlink(link, target(path))
"""


def _appimage(
    app_dir: Path,
    calls: Path,
    *,
    files: dict[str, bytes] | None = None,
    links: dict[str, str] | None = None,
    exit_code: int = 0,
    sleep: float = 0,
) -> Path:
    """Write an executable stand-in for an AppImage runtime that serves ``--appimage-extract``."""
    spec = {
        "files": {path: base64.b64encode(data).decode() for path, data in (files or {}).items()},
        "links": links or {},
        "exit": exit_code,
        "sleep": sleep,
        "log": str(calls),
    }
    path = _destination(app_dir).joinpath("Tool-1.0.0-x86_64.AppImage")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(RUNTIME.format(python=sys.executable, spec=json.dumps(spec)))
    path.chmod(0o755)
    return path


def _calls(path: Path) -> list[list[str]]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_appimage_icon_and_window_class_come_from_its_desktop_entry(app_dir, tmp_path) -> None:
    calls = tmp_path / "calls"
    path = _appimage(app_dir, calls, files={"joplin.desktop": JOPLIN_ENTRY, "joplin.png": PNG, "joplin.svg.bak": b"x"})

    info = install(path, links=(("tool", None),))

    icon = _destination(app_dir).joinpath(".gitnest-icon.png")
    assert (info.icon_path, info.icon_source) == (icon, "appimage")
    assert (info.startup_wm_class, info.categories) == ("Joplin", "Office;")
    assert icon.read_bytes() == PNG
    text = _desktop(tmp_path).read_text()
    assert f"Icon={icon}\n" in text
    assert "StartupWMClass=Joplin\n" in text
    assert "Categories=Office;\n" in text
    assert "Name=tool\n" in text
    assert f'Exec="{path.resolve()}"\n' in text
    assert not any("icon" in note.lower() for note in info.notes)
    record = _record(app_dir)
    assert (record["icon_path"], record["icon_source"]) == (str(icon), "appimage")
    assert (record["startup_wm_class"], record["categories"]) == ("Joplin", "Office;")
    assert _calls(calls) == [["--appimage-extract", "*.desktop"], ["--appimage-extract", "joplin.*"]]


def test_appimage_symlinked_entry_and_icon_are_followed_once(app_dir, tmp_path) -> None:
    calls = tmp_path / "calls"
    icon_path = "usr/share/icons/hicolor/512x512/apps/joplin.png"
    path = _appimage(
        app_dir,
        calls,
        files={"usr/share/applications/joplin.desktop": JOPLIN_ENTRY, icon_path: PNG},
        links={"joplin.desktop": "usr/share/applications/joplin.desktop", "joplin.png": icon_path},
    )

    info = install(path, links=(("tool", None),))

    assert info.icon_path == _destination(app_dir).joinpath(".gitnest-icon.png")
    assert info.icon_path.read_bytes() == PNG
    assert info.startup_wm_class == "Joplin"
    assert len(_calls(calls)) == 4


@pytest.mark.parametrize(("content", "suffix"), [(PNG, ".png"), (SVG, ".svg")])
def test_appimage_falls_back_to_dir_icon_by_content(app_dir, tmp_path, content, suffix) -> None:
    entry = b"[Desktop Entry]\nName=Tool\nExec=AppRun\nIcon=missing\n"
    path = _appimage(app_dir, tmp_path / "calls", files={"tool.desktop": entry, ".DirIcon": content})

    info = install(path, links=(("tool", None),))

    assert info.icon_path == _destination(app_dir).joinpath(f".gitnest-icon{suffix}")
    assert info.icon_path.read_bytes() == content
    assert info.startup_wm_class is None
    assert f"Icon={info.icon_path}\n" in _desktop(tmp_path).read_text()


def test_appimage_dir_icon_of_unknown_type_gives_no_icon(app_dir, tmp_path) -> None:
    path = _appimage(app_dir, tmp_path / "calls", files={".DirIcon": b"GIF89a"})

    info = install(path, links=(("tool", None),))

    assert info.icon_path is None
    assert "Could not read the AppImage icon: .DirIcon is neither a PNG nor an SVG image" in info.notes


def _assert_install_without_icon(info: utils.InstallInfo, tmp_path: Path, reason: str) -> None:
    assert (info.icon_path, info.icon_source) == (None, None)
    [note] = [note for note in info.notes if note.startswith("Could not read the AppImage icon: ")]
    assert reason in note
    text = _desktop(tmp_path).read_text()
    assert "Icon=" not in text
    assert "StartupWMClass=" not in text
    assert "Categories=Utility;\n" in text
    assert info.link_paths == (tmp_path / "bin" / "tool",)


def test_appimage_extract_failure_is_a_note(app_dir, tmp_path) -> None:
    path = _appimage(app_dir, tmp_path / "calls", exit_code=3)

    info = install(path, links=(("tool", None),))

    _assert_install_without_icon(info, tmp_path, "--appimage-extract exited with code 3")
    assert _record(app_dir)["icon_path"] is None


def test_appimage_extract_timeout_is_a_note(app_dir, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(utils, "APPIMAGE_EXTRACT_TIMEOUT", 0.3)
    path = _appimage(app_dir, tmp_path / "calls", sleep=10)

    info = install(path, links=(("tool", None),))

    _assert_install_without_icon(info, tmp_path, "did not finish within 0.3 seconds")


def test_appimage_for_another_architecture_is_a_note(app_dir, tmp_path) -> None:
    path = _destination(app_dir).joinpath("Tool-1.0.0.AppImage")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\x7fELF not for this machine")  # execve fails with ENOEXEC

    info = install(path, links=(("tool", None),))

    _assert_install_without_icon(info, tmp_path, "could not run")


def test_appimage_is_not_run_without_launchers(app_dir, tmp_path) -> None:
    calls = tmp_path / "calls"
    path = _appimage(app_dir, calls, files={"joplin.desktop": JOPLIN_ENTRY, "joplin.png": PNG})

    info = install(path, no_links=True)

    assert (info.icon_path, info.icon_source, info.startup_wm_class) == (None, None, None)
    assert not calls.exists()
    assert not list(_destination(app_dir).glob(".gitnest-icon.*"))


def test_appimage_is_not_run_when_a_launcher_name_is_taken(app_dir, tmp_path) -> None:
    calls = tmp_path / "calls"
    path = _appimage(app_dir, calls, files={"joplin.desktop": JOPLIN_ENTRY, "joplin.png": PNG})
    taken = tmp_path / "bin" / "tool"
    taken.parent.mkdir(parents=True)
    taken.write_text("another tool")

    with pytest.raises(FileExistsError):
        install(path, links=(("tool", None),))

    assert not calls.exists()


# --- archives ----------------------------------------------------------------------


def _zip(app_dir: Path, files: dict[str, bytes], tag: str = "v1.0.0") -> Path:
    path = _destination(app_dir, tag).joinpath("tool.zip")
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in {"tool/bin/tool": b"#!/bin/sh\n", **files}.items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (0o755 if name.endswith("bin/tool") else 0o644) << 16
            archive.writestr(info, content)
    return path


def test_archive_desktop_entry_naming_the_executable_gives_icon_and_window_class(app_dir, tmp_path) -> None:
    entry = b"[Desktop Entry]\nName=Tool\nExec=env GDK_BACKEND=x11 tool %F\nIcon=tool\nStartupWMClass=ToolWin\nCategories=Development\n"
    other = b"[Desktop Entry]\nName=Other\nExec=other\nIcon=other\nStartupWMClass=Other\n"
    path = _zip(
        app_dir,
        {
            "tool/share/applications/other.desktop": other,
            "tool/share/applications/tool.desktop": entry,
            "tool/share/icons/hicolor/48x48/apps/tool.png": PNG,
            "tool/share/icons/hicolor/scalable/apps/tool.svg": SVG,
            "tool/share/icons/hicolor/48x48/apps/other.png": PNG,
        },
    )

    info = install(path, links=(("tool", "bin/tool"),))

    icon = _destination(app_dir).joinpath("share", "icons", "hicolor", "scalable", "apps", "tool.svg")
    assert (info.icon_path, info.icon_source) == (icon, "archive")
    assert (info.startup_wm_class, info.categories) == ("ToolWin", "Development")
    text = _desktop(tmp_path).read_text()
    assert f"Icon={icon}\n" in text
    assert "StartupWMClass=ToolWin\n" in text
    assert "Categories=Development;\n" in text
    assert not list(_destination(app_dir).glob(".gitnest-icon.*"))


@pytest.mark.parametrize(
    ("sizes", "chosen"),
    [
        (("48x48", "256x256"), "256x256/apps/tool.png"),
        (("512x512", "scalable"), "scalable/apps/tool.svg"),
        (("32x32", "24x24@2"), "24x24@2/apps/tool.png"),
    ],
)
def test_archive_hicolor_icon_prefers_scalable_then_the_largest(app_dir, sizes, chosen) -> None:
    files = {
        f"tool/share/icons/hicolor/{size}/apps/tool.{'svg' if size == 'scalable' else 'png'}": PNG for size in sizes
    }
    path = _zip(app_dir, files)

    info = install(path, links=(("tool", "bin/tool"),))

    assert info.icon_path == _destination(app_dir).joinpath("share", "icons", "hicolor", *chosen.split("/"))
    assert (info.icon_source, info.startup_wm_class) == ("archive", None)


def test_archive_with_several_hicolor_icons_gives_none(app_dir, tmp_path) -> None:
    path = _zip(
        app_dir,
        {
            "tool/share/icons/hicolor/48x48/apps/tool.png": PNG,
            "tool/share/icons/hicolor/48x48/apps/helper.png": PNG,
        },
    )

    info = install(path, links=(("tool", "bin/tool"),))

    assert info.icon_path is None
    assert "Icon=" not in _desktop(tmp_path).read_text()


def test_command_line_archive_gets_no_icon_and_no_note(app_dir, tmp_path) -> None:
    path = _zip(app_dir, {"tool/README.md": b"# rg", "tool/doc/rg.1": b".TH RG", "tool/complete/rg.bash": b""})

    info = install(path, links=(("tool", "bin/tool"),))

    assert (info.icon_path, info.icon_source, info.startup_wm_class, info.categories) == (None, None, None, None)
    assert info.notes == ()
    assert _desktop(tmp_path).read_text().endswith("Terminal=false\nCategories=Utility;\n")


# --- --icon ------------------------------------------------------------------------


def test_relative_icon_is_used_inside_the_version(app_dir, tmp_path) -> None:
    path = _zip(app_dir, {"tool/share/pixmaps/tool.svg": SVG, "tool/share/icons/hicolor/48x48/apps/tool.png": PNG})

    info = install(path, links=(("tool", "bin/tool"),), icon="share/pixmaps/tool.svg")

    icon = _destination(app_dir).joinpath("share", "pixmaps", "tool.svg")
    assert (info.icon_path, info.icon_source) == (icon, "option")
    assert f"Icon={icon}\n" in _desktop(tmp_path).read_text()
    assert (_record(app_dir)["icon_path"], _record(app_dir)["icon_source"]) == (str(icon), "option")


@pytest.mark.parametrize("spelling", ["absolute", "home"])
def test_icon_outside_the_version_is_copied_into_it(app_dir, tmp_path, spelling) -> None:
    image = tmp_path.joinpath("home", "Pictures", "tool.PNG")
    image.parent.mkdir(parents=True)
    image.write_bytes(PNG)
    path = _zip(app_dir, {})

    info = install(path, links=(("tool", "bin/tool"),), icon=str(image) if spelling == "absolute" else "~/Pictures/tool.PNG")

    copy = _destination(app_dir).joinpath(".gitnest-icon.png")
    assert (info.icon_path, info.icon_source) == (copy, "option")
    assert copy.read_bytes() == PNG
    assert f"Icon={copy}\n" in _desktop(tmp_path).read_text()


def test_icon_replaces_appimage_detection(app_dir, tmp_path) -> None:
    calls = tmp_path / "calls"
    path = _appimage(app_dir, calls, files={"joplin.desktop": JOPLIN_ENTRY, "joplin.png": PNG})
    image = tmp_path / "mine.svg"
    image.write_bytes(SVG)

    info = install(path, links=(("tool", None),), icon=image)

    assert (info.icon_path, info.icon_source, info.startup_wm_class) == (
        _destination(app_dir).joinpath(".gitnest-icon.svg"), "option", None,
    )
    assert not calls.exists()


def _assert_nothing_installed(app_dir: Path, tmp_path: Path, archive: Path) -> None:
    assert not (tmp_path / "bin" / "tool").exists()
    assert not _desktop(tmp_path).exists()
    assert archive.exists()
    assert sorted(path.name for path in _destination(app_dir).iterdir()) == ["tool.zip"]
    assert not app_dir.joinpath("installs.yaml").exists()


@pytest.mark.parametrize(
    ("icon", "message"),
    [
        ("notes.txt", "Unsupported icon file: notes.txt. Shortcut icons must be .png, .svg, or .xpm images."),
        ("share/missing.png", "Icon file not found in the installed version"),
        ("/nonexistent/tool.png", "Icon file not found: /nonexistent/tool.png"),
        ("../outside.png", "Icon path must stay inside the installed version"),
    ],
)
def test_invalid_icon_fails_before_any_launcher(app_dir, tmp_path, icon, message) -> None:
    path = _zip(app_dir, {"tool/share/tool.png": PNG})

    with pytest.raises(ValueError, match=message.replace(".", r"\.")):
        install(path, links=(("tool", "bin/tool"),), icon=icon)

    _assert_nothing_installed(app_dir, tmp_path, path)


def test_copied_icon_never_replaces_an_archive_member(app_dir, tmp_path) -> None:
    path = _zip(app_dir, {"tool/.gitnest-icon.png": b"release file"})
    image = tmp_path / "tool.png"
    image.write_bytes(PNG)

    with pytest.raises(FileExistsError, match="Icon target exists"):
        install(path, links=(("tool", "bin/tool"),), icon=image)

    _assert_nothing_installed(app_dir, tmp_path, path)


def test_icon_with_no_links_is_refused(app_dir) -> None:
    path = _zip(app_dir, {})

    with pytest.raises(ValueError, match="--no-links"):
        install(path, no_links=True, icon="share/tool.png")


def test_cli_icon_with_no_links_is_a_usage_error(app_dir, capsys) -> None:
    path = _zip(app_dir, {})

    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "--no-links", "--icon", "tool.png", str(path)])

    assert exc.value.code == 2
    assert "argument --icon: not allowed with argument --no-links" in capsys.readouterr().err
    assert path.exists()


def test_cli_reports_the_icon(app_dir, tmp_path, capsys) -> None:
    path = _zip(app_dir, {"tool/share/tool.svg": SVG})

    cli.main(["install", "-l", "tool:bin/tool", "--icon", "share/tool.svg", str(path)])

    icon = _destination(app_dir).joinpath("share", "tool.svg")
    err = capsys.readouterr().err
    assert f"Shortcut {_desktop(tmp_path)}\n" in err
    assert f"Icon {icon} (from option)\n" in err
    assert err.index("Shortcut ") < err.index("Icon ")


@pytest.mark.parametrize(("platform", "host"), [("darwin", "macos"), ("win32", "windows")])
def test_icon_is_ignored_with_a_note_outside_linux(app_dir, tmp_path, monkeypatch, platform, host) -> None:
    monkeypatch.setattr(utils.sys, "platform", platform)
    monkeypatch.setattr(platforms, "detect_platform", lambda: Platform(host, "x86_64", None))
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    path = _zip(app_dir, {})

    info = install(path, links=(("tool", "bin/tool"),), icon="app.png")

    assert (info.icon_path, info.icon_source) == (None, None)
    assert "Shortcut icons apply on Linux only; --icon app.png was ignored." in info.notes
    [shortcut] = info.shortcut_paths
    assert "app.png" not in shortcut.read_text()


def test_cli_passes_icon_to_switch_and_downloads(app_dir, monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_switch(name: str, tag: str, **kwargs: object) -> utils.SwitchInfo:
        called["switch"] = kwargs["icon"]
        return utils.SwitchInfo(provider="github", owner="acme", repo="tool", tag=tag, install_id="x")

    def fake_install_from_url(url: str, **kwargs: object) -> utils.DownloadInstallInfo:
        called["download"] = kwargs["icon"]
        raise ValueError("stop after the options")

    monkeypatch.setattr(cli, "switch", fake_switch)
    monkeypatch.setattr(cli, "install_from_url", fake_install_from_url)

    cli.main(["switch", "--icon", "share/tool.svg", "tool", "v1.0.0"])
    with pytest.raises(SystemExit):
        cli.main(["install", "-D", "-l", "tool", "--icon", "/tmp/tool.png", "github/acme/tool"])

    assert called == {"switch": "share/tool.svg", "download": "/tmp/tool.png"}
