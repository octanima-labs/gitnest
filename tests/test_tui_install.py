"""Install panel of the terminal UI, driven with Textual's pilot against mocked forge responses."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from typing import Any

import pytest
import responses
from textual.widgets import DataTable, Input, RichLog, Static, TabbedContent
from tui_support import (
    FD,
    RIPGREP,
    Conf,
    api,
    download_calls,
    fd_versions,
    isolate,
    launcher,
    records,
    release_json,
    runs,
    serve_release,
    tag_dir,
    zip_bytes,
)

from gitnest import platforms, syspkg, ui, utils
from gitnest.platforms import Platform
from gitnest.syspkg import PackageInfo
from gitnest.tui.app import GitnestApp, ProgressState
from gitnest.tui.dialogs import LaunchersDialog
from gitnest.tui.install import FILE_MODE, InstallScreen
from gitnest.tui.model import PanelState

SIZE = (80, 24)
GNU = "fd-v10.4.0-x86_64-unknown-linux-gnu.zip"


@pytest.fixture
def app_dir(monkeypatch, tmp_path) -> Path:
    return isolate(monkeypatch, tmp_path)


@pytest.fixture
def http() -> Any:
    responses.start()
    yield responses
    responses.stop()
    responses.reset()


def _fd_release(tmp_path: Path, tag: str = "v10.4.0", *, latest: bool = True) -> None:
    serve_release(
        FD,
        tag,
        {
            f"fd-{tag}-x86_64-unknown-linux-gnu.zip": zip_bytes(tmp_path, tag),
            f"fd-{tag}-x86_64-unknown-linux-musl.zip": zip_bytes(tmp_path, tag),
            f"fd-{tag}-aarch64-apple-darwin.zip": b"mac",
        },
        latest=latest,
    )


class Notes:
    def __init__(self, app: GitnestApp, monkeypatch: Any) -> None:
        self.items: list[tuple[str, str]] = []
        monkeypatch.setattr(app, "notify", self.add)

    def add(self, message: str, *, severity: str = "information", **_options: Any) -> None:
        self.items.append((message, severity))

    def text(self, severity: str | None = None) -> str:
        return "\n".join(message for message, level in self.items if severity is None or level == severity)


def _app(monkeypatch) -> tuple[GitnestApp, Notes]:
    app = GitnestApp()
    ui.attach_handler(app.handler)
    return app, Notes(app, monkeypatch)


async def _settle(pilot) -> None:
    await pilot.pause()
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()


async def _until(pilot, condition, attempts: int = 50) -> None:
    for _attempt in range(attempts):
        if condition():
            return
        await pilot.pause(0.02)
    raise AssertionError("condition never became true")


def _panel(app: GitnestApp) -> InstallScreen:
    screen = app.screen
    assert isinstance(screen, InstallScreen)
    return screen


def _summary(app: GitnestApp) -> str:
    return " ".join(str(_panel(app).query_one("#summary", Static).render()).split())


def _offered(app: GitnestApp) -> list[str]:
    panel = _panel(app)
    return [
        str(button.id).removeprefix("do-")
        for button in panel.query("#actions Button")
        if str(button.id).startswith("do-") and button.display
    ]


def _log(app: GitnestApp) -> str:
    return " ".join(" ".join(strip.text for strip in app.query_one("#log", RichLog).lines).split())


async def _open(pilot, target: str | None = None) -> InstallScreen:
    await pilot.press("i")
    await pilot.pause()
    panel = _panel(pilot.app)
    if target is not None:
        panel.query_one("#target", Input).value = target
        await pilot.pause()
    return panel


async def _check(pilot) -> None:
    _panel(pilot.app).query_one("#target", Input).focus()
    await pilot.press("enter")
    await _settle(pilot)


async def _act(pilot, action: str) -> None:
    await pilot.click(f"#do-{action}")
    await _settle(pilot)


# --- opening and checking -------------------------------------------------------------


async def test_panel_opens_prefilled_and_escape_closes(app_dir, monkeypatch) -> None:
    fd_versions(app_dir)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("down", "down", "down")
        panel = await _open(pilot)
        assert panel.query_one("#target", Input).value == FD
        await pilot.press("escape")
        assert not isinstance(app.screen, InstallScreen)


async def test_check_shows_the_selection_and_downloads_nothing(app_dir, tmp_path, monkeypatch, http) -> None:
    _fd_release(tmp_path)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)

        panel = _panel(app)
        assert panel.state == PanelState.CHECKED
        summary = _summary(app)
        assert "Release v10.4.0 · stable · linux x86_64 gnu" in summary
        assert f"Selected {GNU}" in summary
        table = panel.query_one("#assets", DataTable)
        rows = {str(table.get_row_at(index)[1]): str(table.get_row_at(index)[0]) for index in range(table.row_count)}
        assert rows[GNU] == "selected"
        assert rows["fd-v10.4.0-aarch64-apple-darwin.zip"] == "excluded"
        assert "built for macos" in str(table.get_row(table.coordinate_to_cell_key((2, 0)).row_key)[2])
        assert _offered(app) == ["download", "install"]
        assert download_calls(FD) == []

        panel.query_one("#ext", Input).value = ".tar.gz"
        await pilot.pause()
        assert panel.state == PanelState.EDITING
        assert _offered(app) == []
        assert panel.query_one("#assets", DataTable).row_count == 0


async def test_selector_and_kind_are_rejected_with_the_cli_message(app_dir, monkeypatch) -> None:
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot, "github/sharkdp/fd/.zip")
        panel.query_one("#ext", Input).value = ".tar.gz"
        await _check(pilot)

        assert "its selector already sets the asset kind" in _summary(app)
        assert panel.state == PanelState.EDITING


async def test_unknown_tag_shows_the_cli_explanation(app_dir, monkeypatch, http) -> None:
    http.get(f"{api(FD)}/releases/tags/v9.9.9", json={"message": "Not Found"}, status=404)
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, f"{FD}/v9.9.9")
        await _check(pilot)

        summary = _summary(app)
        assert "Not found on github" in summary
        assert "tags match exactly" in summary
        assert _panel(app).state == PanelState.FAILED
        assert _offered(app) == []
        assert "Not found on github" in notes.text("error")


async def test_no_match_offers_nothing(app_dir, monkeypatch, http) -> None:
    serve_release(FD, "v1", {"fd-v1-aarch64-apple-darwin.zip": b"mac"})
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)

        assert "Nothing fits this machine" in _summary(app)
        assert _offered(app) == []


# --- installing -----------------------------------------------------------------------


async def test_install_a_new_app_names_its_launcher(app_dir, tmp_path, monkeypatch, http) -> None:
    serve_release(RIPGREP, "14.1.0", {"ripgrep-14.1.0-x86_64-unknown-linux-gnu.zip": zip_bytes(tmp_path, "14.1.0", "rg")})
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, RIPGREP)
        await _check(pilot)
        await pilot.click("#do-install")
        await _until(pilot, lambda: isinstance(app.screen, LaunchersDialog))
        dialog = app.screen
        assert dialog.query_one("#name-0", Input).value == "ripgrep"
        dialog.query_one("#name-0", Input).value = "rg"
        dialog.query_one("#name-0", Input).focus()
        await pilot.press("enter")
        await _settle(pilot)

        assert launcher(tmp_path, "rg").exists()
        summary = _summary(app)
        assert "Installed ripgrep-14.1.0-x86_64-unknown-linux-gnu.zip as archive" in summary
        assert "Launchers:" in summary and "rg" in summary
        assert _panel(app).state == PanelState.DONE
        assert notes.text("error") == ""
        assert app.selected_app() is not None and app.selected_app().repo_key == RIPGREP  # type: ignore[union-attr]


async def test_install_a_bare_executable_without_shortcuts(app_dir, tmp_path, monkeypatch, http) -> None:
    elf = b"\x7fELF" + bytes([2, 1, 1]) + bytes(11) + (62).to_bytes(2, "little") + bytes(44)
    serve_release(FD, "v1", {"fd-x86_64-unknown-linux-gnu": elf})
    shortcut = tmp_path / "home" / ".local" / "share" / "applications" / "gitnest-fd.desktop"
    shortcut.parent.mkdir(parents=True)
    shortcut.write_text("[Desktop Entry]\nName=someone else's\n")
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)
        await pilot.click("#do-install")
        await _until(pilot, lambda: isinstance(app.screen, LaunchersDialog))
        dialog = app.screen
        assert isinstance(dialog, LaunchersDialog) and not dialog.shortcuts
        dialog.query_one("#name-0", Input).focus()
        await pilot.press("enter")
        await _settle(pilot)

        assert launcher(tmp_path, "fd").exists()
        assert "as executable" in _summary(app)
        assert shortcut.read_text() == "[Desktop Entry]\nName=someone else's\n"
        assert notes.text("error") == ""


async def test_choosing_no_launchers_installs_without_them(app_dir, tmp_path, monkeypatch, http) -> None:
    serve_release(RIPGREP, "14.1.0", {"ripgrep-14.1.0-x86_64-unknown-linux-gnu.zip": zip_bytes(tmp_path, "14.1.0", "rg")})
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, RIPGREP)
        await _check(pilot)
        await pilot.click("#do-install")
        await _until(pilot, lambda: isinstance(app.screen, LaunchersDialog))
        await pilot.press("escape")
        await _settle(pilot)

        [record] = records(app_dir, RIPGREP)
        assert record["link_paths"] == []


async def test_tie_is_picked_in_the_list(app_dir, tmp_path, monkeypatch, http) -> None:
    assets = {name: zip_bytes(tmp_path, "v1") for name in ("tool-a-x86_64-linux.zip", "tool-b-x86_64-linux.zip")}
    serve_release(FD, "v1", assets)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)
        assert "Pick one" in _summary(app)
        assert _offered(app) == []

        table = _panel(app).query_one("#assets", DataTable)
        table.focus()
        table.move_cursor(row=table.get_row_index("tool-b-x86_64-linux.zip"))
        await pilot.press("enter")
        await pilot.pause()
        assert "Selected tool-b-x86_64-linux.zip" in _summary(app)
        assert _offered(app) == ["download", "install"]

        await pilot.click("#do-install")
        await _until(pilot, lambda: isinstance(app.screen, LaunchersDialog))
        await pilot.press("escape")
        await _settle(pilot)

        assert download_calls(FD) == [f"{api(FD)}/releases/assets/v1/tool-b-x86_64-linux.zip"]


async def test_update_and_side_by_side(app_dir, tmp_path, monkeypatch, http) -> None:
    fd_versions(app_dir)
    _fd_release(tmp_path)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)
        assert _offered(app) == ["download", "update", "side_by_side"]

        await _act(pilot, "side_by_side")
        assert runs(tmp_path, app_dir, "fd", FD, "v10.2.0")
        assert any(record["tag"] == "v10.4.0" and record["link_paths"] == [] for record in records(app_dir, FD))
        assert "installed but not active" in _summary(app)


async def test_update_makes_the_new_version_active_and_reports_retention(app_dir, tmp_path, monkeypatch, http) -> None:
    fd_versions(app_dir)
    _fd_release(tmp_path)
    monkeypatch.setattr(utils, "CONF", Conf(app_dir, KEEP_VERSIONS=2))
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)
        await _act(pilot, "update")

        assert runs(tmp_path, app_dir, "fd", FD, "v10.4.0")
        assert sorted(record["tag"] for record in records(app_dir, FD)) == ["v10.2.0", "v10.4.0"]
        summary = _summary(app)
        assert "Updated github/sharkdp/fd to v10.4.0 as archive" in summary
        assert "v10.4.0 is now active (was v10.2.0)" in summary
        assert "Removed github/sharkdp/fd v9.0.0" in summary
        assert "Updated github/sharkdp/fd to v10.4.0" in _log(app)


async def test_installed_inactive_tag_offers_switch(app_dir, tmp_path, monkeypatch, http) -> None:
    fd_versions(app_dir)
    _fd_release(tmp_path, "v9.0.0", latest=False)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, f"{FD}/v9.0.0")
        await _check(pilot)
        assert _offered(app) == ["download", "switch"]
        assert "installed but inactive" in _summary(app)

        await _act(pilot, "switch")
        assert runs(tmp_path, app_dir, "fd", FD, "v9.0.0")
        assert "v9.0.0 is now active (was v10.2.0)" in _summary(app)


async def test_active_tag_shows_a_notice(app_dir, tmp_path, monkeypatch, http) -> None:
    fd_versions(app_dir)
    _fd_release(tmp_path, "v10.2.0", latest=False)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, f"{FD}/v10.2.0")
        await _check(pilot)

        assert _offered(app) == []
        assert "is installed and active; nothing to do" in _summary(app)


async def test_release_changed_since_the_check(app_dir, tmp_path, monkeypatch, http) -> None:
    _fd_release(tmp_path)
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)
        newer = release_json(FD, "v10.5.0", {"fd-v10.5.0-x86_64-unknown-linux-gnu.zip": b"z"})
        http.replace(responses.GET, f"{api(FD)}/releases/latest", json=newer)
        await _act(pilot, "install")

        assert "changed since the check" in _summary(app)
        assert "changed since the check" in notes.text("error")
        assert download_calls(FD) == []
        assert records(app_dir, FD) == []


async def test_download_only_records_nothing(app_dir, tmp_path, monkeypatch, http) -> None:
    _fd_release(tmp_path)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)
        await _act(pilot, "download")

        assert (tag_dir(app_dir, FD, "v10.4.0") / GNU).exists()
        assert records(app_dir, FD) == []
        assert f"Downloaded {GNU}" in _summary(app)


# --- progress and cancellation --------------------------------------------------------


async def test_cancelled_download_leaves_nothing(app_dir, tmp_path, monkeypatch, http) -> None:
    _fd_release(tmp_path)
    monkeypatch.setattr(ProgressState, "cancelled", property(lambda self: self.cancellable))
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)
        await _act(pilot, "install")

        assert list(tag_dir(app_dir, FD, "v10.4.0").iterdir()) == []
        assert not (app_dir / "installs.yaml").exists()
        assert _panel(app).state == PanelState.CHECKED
        assert "nothing was saved" in _summary(app)
        assert _offered(app) == ["download", "install"]
        assert notes.text("error") == ""


async def test_escape_cancels_a_running_download_instead_of_closing(app_dir, monkeypatch) -> None:
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot, FD)
        progress = ProgressState(app, "fd.zip", 100, True)
        panel.state = PanelState.RUNNING
        app.show_progress(progress)
        await pilot.pause()
        assert "fd.zip" in str(panel.query_one("#status").render())
        assert panel.query_one("#cancel").display is True

        await pilot.press("escape")

        assert progress.cancelled is True
        assert isinstance(app.screen, InstallScreen)
        app.show_progress(None)


async def test_progress_text_shows_size_and_speed(monkeypatch) -> None:
    app = GitnestApp()
    state = ProgressState(app, "fd.zip", 4 * 1024 * 1024, True)
    state.completed = 1024 * 1024

    text = state.text()

    assert text.startswith("fd.zip  1.0 MiB / 4.0 MiB  ")
    assert text.endswith("/s")


# --- local files ----------------------------------------------------------------------


async def test_direct_target_switches_to_local_file_mode(app_dir, monkeypatch) -> None:
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot, "direct/acme/tool/1.2")
        await _check(pilot)

        assert panel.query_one(TabbedContent).active == FILE_MODE
        assert panel.query_one("#from", Input).value == "direct/acme/tool/1.2"
        assert "Direct apps are downloaded manually" in _summary(app)
        assert app.focused is panel.query_one("#path", Input)


@pytest.mark.skipif(sys.platform == "win32", reason="AppImages are Linux files")
async def test_local_file_install_with_origin(app_dir, tmp_path, monkeypatch) -> None:
    image = tmp_path / "downloads" / "tool-1.2-x86_64.AppImage"
    image.parent.mkdir()
    image.write_bytes(b"#!/bin/sh\necho tool\n")
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot)
        panel.query_one(TabbedContent).active = FILE_MODE
        await pilot.pause()
        panel.query_one("#path", Input).value = str(image)
        panel.query_one("#from", Input).value = "direct/acme/tool/1.2"
        panel.query_one("#origin", Input).value = "https://example.org/tool"
        panel.query_one("#path", Input).focus()
        await pilot.press("enter")
        await _settle(pilot)
        assert "direct/acme/tool 1.2" in _summary(app)
        assert _offered(app) == ["install"]

        await pilot.click("#do-install")
        await _until(pilot, lambda: isinstance(app.screen, LaunchersDialog))
        await pilot.press("escape")
        await _settle(pilot)

        [record] = records(app_dir, "direct/acme/tool")
        assert (record["tag"], record["kind"], record["origin"]) == ("1.2", "appimage", "https://example.org/tool")
        assert notes.text("error") == ""


async def test_local_installer_shows_the_handoff(app_dir, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(platforms, "detect_platform", lambda: Platform("windows", "x86_64"))
    setup = tmp_path / "downloads" / "tool-setup-1.2.exe"
    setup.parent.mkdir()
    setup.write_bytes(b"MZ")
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot)
        panel.query_one(TabbedContent).active = FILE_MODE
        await pilot.pause()
        panel.query_one("#path", Input).value = str(setup)
        panel.query_one("#from", Input).value = "direct/acme/tool/1.2"
        panel.query_one("#path", Input).focus()
        await pilot.press("enter")
        await _settle(pilot)

        summary = _summary(app)
        assert "gitnest does not run installers" in summary
        assert "--untrusted --from 'direct/acme/tool/1.2'" in summary
        assert _offered(app) == ["confirm_install"]
        assert panel.query_one("#copy").display
        assert notes.text("error") == ""


async def test_local_file_outside_app_dir_needs_a_release(app_dir, tmp_path, monkeypatch) -> None:
    path = tmp_path / "tool.zip"
    path.write_bytes(b"zip")
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot)
        panel.query_one(TabbedContent).active = FILE_MODE
        await pilot.pause()
        panel.query_one("#path", Input).value = str(path)
        panel.query_one("#path", Input).focus()
        await pilot.press("enter")
        await _settle(pilot)

        assert "--untrusted --from PROVIDER/OWNER/REPO/TAG" in _summary(app)
        assert _offered(app) == []


# --- system packages and processes ----------------------------------------------------


async def test_deb_handoff_and_confirm(app_dir, tmp_path, monkeypatch, http) -> None:
    installed: dict[str, tuple[str, ...]] = {}
    monkeypatch.setattr("gitnest.remotes.host_package_kinds", lambda: frozenset({".deb"}))
    monkeypatch.setattr(syspkg, "detect_linux_family", lambda: "debian")
    monkeypatch.setattr(
        syspkg, "read_package", lambda path: PackageInfo(name="fd", version="10.4.0", arch="amd64", kind=".deb")
    )
    monkeypatch.setattr(syspkg, "installed_versions", lambda name, kind: installed.get(name, ()))
    serve_release(FD, "v10.4.0", {"fd_10.4.0_amd64.deb": b"deb"})
    app, notes = _app(monkeypatch)
    copied: list[str] = []
    monkeypatch.setattr(app, "copy_to_clipboard", copied.append)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot, FD)
        panel.query_one("#ext", Input).value = ".deb"
        await _check(pilot)
        await _act(pilot, "install")

        path = tag_dir(app_dir, FD, "v10.4.0") / "fd_10.4.0_amd64.deb"
        summary = _summary(app)
        origin = "https://github.com/sharkdp/fd/releases/download/v10.4.0/fd_10.4.0_amd64.deb"
        assert syspkg.install_handoff_command("apt", path, origin=origin) in summary
        assert records(app_dir, FD) == []

        await pilot.click("#copy")
        assert copied and copied[0].startswith("sudo apt install")

        await _act(pilot, "confirm_install")
        assert "not installed" in _summary(app)
        assert records(app_dir, FD) == []

        installed["fd"] = ("10.4.0",)
        await _act(pilot, "confirm_install")
        [record] = records(app_dir, FD)
        assert record["kind"] == "system_package"
        assert record["origin"] == "https://github.com/sharkdp/fd/releases/download/v10.4.0/fd_10.4.0_amd64.deb"
        assert "Confirmed apt package fd 10.4.0" in _summary(app)
        assert "not installed" in notes.text("error")


async def test_windows_installer_handoff_runs_nothing_and_confirms(app_dir, monkeypatch, http) -> None:
    monkeypatch.setattr(platforms, "detect_platform", lambda: Platform("windows", "x86_64"))
    monkeypatch.setattr(utils, "_is_windows_host", lambda: True)
    monkeypatch.setattr(utils, "_installed_programs", lambda: ())
    started: list[object] = []
    monkeypatch.setattr(utils.subprocess, "Popen", lambda command, **kwargs: started.append(command))
    serve_release(FD, "v10.4.0", {"fd-setup-10.4.0.exe": b"MZ-setup", "fd-portable.exe": b"MZ"})
    app, notes = _app(monkeypatch)
    copied: list[str] = []
    monkeypatch.setattr(app, "copy_to_clipboard", copied.append)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, f"{FD}/*setup*.exe")
        await _check(pilot)
        await _act(pilot, "install")

        path = tag_dir(app_dir, FD, "v10.4.0") / "fd-setup-10.4.0.exe"
        summary = _summary(app)
        assert "gitnest does not run installers" in summary
        assert f"Start-Process -Wait -FilePath '{path}'" in summary
        assert started == []
        assert path.exists()
        assert records(app_dir, FD) == []

        await pilot.click("#copy")
        assert copied and copied[0].startswith("Start-Process -Wait -FilePath")

        await _act(pilot, "confirm_install")
        [record] = records(app_dir, FD)
        assert (record["kind"], record["verified"]) == ("windows_installer", False)
        assert record["origin"].endswith("/fd-setup-10.4.0.exe")
        assert "Confirmed Windows installer fd-setup-10.4.0.exe (not verified)" in _summary(app)
        assert started == []
        assert notes.text("error") == ""


async def test_failed_pipx_install_shows_the_error(app_dir, tmp_path, monkeypatch, http) -> None:
    serve_release(RIPGREP, "1.0", {"rg_tool-1.0-py3-none-any.whl": b"wheel"})
    monkeypatch.setattr(utils, "_pipx_command", lambda source, suffix: [sys.executable, "-c", "raise SystemExit(1)"])
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot, RIPGREP)
        panel.query_one("#pipx").value = True  # type: ignore[attr-defined]
        await _check(pilot)
        await _act(pilot, "install")

        assert "exited with code 1" in _summary(app)
        assert "exited with code 1" in notes.text("error")
        assert records(app_dir, RIPGREP) == []
        assert (tag_dir(app_dir, RIPGREP, "1.0") / "rg_tool-1.0-py3-none-any.whl").exists()


async def test_pipx_output_goes_to_the_log_pane(app_dir, tmp_path, monkeypatch, http, capfd) -> None:
    serve_release(RIPGREP, "1.0", {"rg_tool-1.0-py3-none-any.whl": b"wheel"})
    child = "print('installed package rg-tool 1.0, installed using Python 3')"
    monkeypatch.setattr(utils, "_pipx_command", lambda source, suffix: [sys.executable, "-c", child])
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot, RIPGREP)
        panel.query_one("#pipx").value = True  # type: ignore[attr-defined]
        await _check(pilot)
        await _act(pilot, "install")

        assert "installed package rg-tool 1.0" in _log(app)
        [record] = records(app_dir, RIPGREP)
        assert (record["kind"], record["pipx_name"]) == ("pipx", "rg-tool")
        assert notes.text("error") == ""
    captured = capfd.readouterr()
    assert "installed package" not in captured.out + captured.err


async def test_help_and_footer_list_the_install_key(app_dir, monkeypatch) -> None:
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("question_mark")
        assert "Open the install panel" in str(app.screen.query_one("#keys", Static).render())
        await pilot.press("escape")
        assert any(binding.key == "i" and binding.show for binding in app.BINDINGS)  # type: ignore[union-attr]


# --- verification ---------------------------------------------------------------------



def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _serve_with_digest(tmp_path: Path) -> bytes:
    """Serve fd v10.4.0 whose gnu asset has a forge digest; return that asset's bytes."""
    gnu = zip_bytes(tmp_path, "v10.4.0")
    assets = {GNU: gnu, "fd-v10.4.0-aarch64-apple-darwin.zip": b"mac"}
    payload = release_json(FD, "v10.4.0", assets)
    payload["assets"][0]["digest"] = f"sha256:{_sha(gnu)}"
    responses.get(f"{api(FD)}/releases/latest", json=payload)
    for name, content in assets.items():
        responses.get(f"{api(FD)}/releases/assets/v10.4.0/{name}", body=content)
    return gnu


async def test_check_shows_the_forge_digest_and_install_records_it(app_dir, tmp_path, monkeypatch, http) -> None:
    gnu = _serve_with_digest(tmp_path)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)
        assert f"Digest: forge ({_sha(gnu)})" in _summary(app)

        await _act(pilot, "download")
        assert f"Verified {GNU} (forge)" in _summary(app)


async def test_tied_assets_read_the_picked_ones_checksum_without_downloading(app_dir, tmp_path, monkeypatch, http) -> None:
    a, b = zip_bytes(tmp_path, "a"), zip_bytes(tmp_path, "b")
    sums = f"{_sha(a)}  tool-a-x86_64-linux.zip\n{_sha(b)}  tool-b-x86_64-linux.zip\n".encode()
    serve_release(FD, "v1", {"tool-a-x86_64-linux.zip": a, "tool-b-x86_64-linux.zip": b, "SHA256SUMS": sums})
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _open(pilot, FD)
        await _check(pilot)
        assert download_calls(FD) == []  # a tie reads no checksum file yet

        table = _panel(app).query_one("#assets", DataTable)
        table.focus()
        table.move_cursor(row=table.get_row_index("tool-b-x86_64-linux.zip"))
        await pilot.press("enter")
        await _settle(pilot)

        assert f"Digest: checksum-file SHA256SUMS ({_sha(b)})" in _summary(app)
        assert _offered(app) == ["download", "install"]
        assert download_calls(FD) == [f"{api(FD)}/releases/assets/v1/SHA256SUMS"]
        assert not app_dir.exists() or not any(app_dir.rglob("*.zip"))


async def test_required_digest_blocks_the_actions(app_dir, tmp_path, monkeypatch, http) -> None:
    _fd_release(tmp_path)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot, FD)
        panel.query_one("#require-digest").value = True  # type: ignore[attr-defined]
        await pilot.pause()
        await _check(pilot)

        assert _offered(app) == []
        assert "verification is required" in _summary(app)
        assert download_calls(FD) == []


async def test_require_digest_toggle_defaults_to_the_setting(app_dir, monkeypatch) -> None:
    from gitnest.tui import install as tui_install

    monkeypatch.setattr(tui_install, "CONF", Conf(app_dir, REQUIRE_DIGEST=True))
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot)
        assert panel.query_one("#require-digest").value is True  # type: ignore[attr-defined]


async def test_malformed_digest_is_reported_before_checking(app_dir, monkeypatch, http) -> None:
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot, FD)
        panel.query_one("#sha256", Input).value = "1234"
        await pilot.pause()
        await _check(pilot)

        assert "64 hexadecimal characters" in _summary(app)
        assert len(http.calls) == 0


async def test_local_file_with_a_wrong_digest_is_kept(app_dir, tmp_path, monkeypatch) -> None:
    image = tmp_path / "downloads" / "tool-1.2-x86_64.AppImage"
    image.parent.mkdir()
    image.write_bytes(b"#!/bin/sh\necho tool\n")
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        panel = await _open(pilot)
        panel.query_one(TabbedContent).active = FILE_MODE
        await pilot.pause()
        panel.query_one("#path", Input).value = str(image)
        panel.query_one("#from", Input).value = "direct/acme/tool/1.2"
        panel.query_one("#sha256", Input).value = _sha(b"other")
        panel.query_one("#path", Input).focus()
        await pilot.press("enter")
        await _settle(pilot)

        summary = _summary(app)
        assert f"expected {_sha(b'other')} (user), got {_sha(image.read_bytes())}" in summary
        assert _offered(app) == []
        assert image.exists()
        assert records(app_dir, "direct/acme/tool") == []
