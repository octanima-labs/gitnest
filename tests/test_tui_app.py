"""Terminal UI driven with Textual's test pilot over real APP_DIR trees."""

from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml
from textual.widgets import Footer, RichLog, Static, Tree
from tui_support import (
    FD,
    RIPGREP,
    add_record,
    archive,
    fd_versions,
    isolate,
    launcher,
    records,
    runs,
    tag_dir,
)

from gitnest import install, syspkg, ui, utils
from gitnest.tui import app as tui_app
from gitnest.tui.app import GitnestApp, VersionTable
from gitnest.tui.dialogs import (
    KEYS,
    ConfirmDialog,
    HandoffDialog,
    HelpDialog,
    LaunchersDialog,
)

SIZE = (80, 24)


@pytest.fixture
def app_dir(monkeypatch, tmp_path) -> Path:
    return isolate(monkeypatch, tmp_path)


class Notes:
    """Collects the app's notifications instead of showing them."""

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


def _log(app: GitnestApp) -> str:
    return " ".join(" ".join(strip.text for strip in app.query_one("#log", RichLog).lines).split())


def _static(app: GitnestApp, selector: str) -> str:
    return str(app.screen.query_one(selector, Static).render())


async def _settle(pilot) -> None:
    await pilot.pause()
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()


def _rows(app: GitnestApp) -> list[tuple[str, str]]:
    table = app.query_one(VersionTable)
    return [(str(table.get_row_at(index)[1]), str(table.get_row_at(index)[0])) for index in range(table.row_count)]


def _tree_apps(app: GitnestApp) -> list[str]:
    return [node.data for node in tui_app._leaves(app.query_one("#apps", Tree).root)]


async def _select(pilot, repo_key: str, tag: str | None = None) -> None:
    app: GitnestApp = pilot.app
    tree = app.query_one("#apps", Tree)
    tree.focus()
    tree.move_cursor(next(node for node in tui_app._leaves(tree.root) if node.data == repo_key))
    await pilot.pause()
    if tag is None:
        return
    table = app.query_one(VersionTable)
    selected = app.selected_app()
    assert selected is not None
    version = next(version for version in selected.versions if version.tag == tag)
    table.focus()
    table.move_cursor(row=table.get_row_index(tui_app._version_key(version)))
    await pilot.pause()
    assert app.selected_version() == version


# --- browsing -------------------------------------------------------------------------


async def test_browse_shows_versions_states_and_launchers(app_dir, tmp_path, monkeypatch) -> None:
    fd_versions(app_dir)
    archive(app_dir, RIPGREP, "14.1.0")
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        assert _tree_apps(app) == [RIPGREP, FD]
        tree = app.query_one("#apps", Tree)
        assert [str(node.label) for node in tree.root.children] == ["github"]
        assert [str(node.label) for node in tree.root.children[0].children] == ["BurntSushi", "sharkdp"]

        await pilot.press("down", "down", "down")
        assert app.selected_app().repo_key == FD  # type: ignore[union-attr]
        assert _rows(app) == [("v10.2.0", "● active"), ("v9.0.0", "○ installed"), ("v10.3.0", "↓ downloaded")]
        await pilot.press("enter")
        assert app.focused is app.query_one(VersionTable)
        details = _static(app, "#details")
        assert f"Launchers: {launcher(tmp_path, 'fd')}" in details
        assert "● active" in details

        await pilot.press("down", "down")
        assert "Downloaded only" in _static(app, "#details")
        assert app.query_one("#banner").display is False


async def test_filter_narrows_and_escape_clears(app_dir, monkeypatch) -> None:
    fd_versions(app_dir)
    archive(app_dir, RIPGREP, "14.1.0")
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("slash", "R", "i", "P")
        assert _tree_apps(app) == [RIPGREP]
        await pilot.press("z")
        assert _tree_apps(app) == []
        assert "No apps match 'RiPz'" in _static(app, "#empty")

        await pilot.press("escape")
        assert _tree_apps(app) == [RIPGREP, FD]
        assert app.focused is app.query_one("#apps", Tree)


async def test_empty_app_dir_explains_how_to_install(app_dir, monkeypatch) -> None:
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        assert "gitnest install -D PROVIDER/OWNER/REPO" in _static(app, "#empty")
        assert app.query_one(VersionTable).display is False
        await pilot.press("u")
        assert "Select an app first." in _notes.text("warning")


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
async def test_interrupted_switch_warning_is_shown(app_dir, tmp_path, monkeypatch) -> None:
    fd_versions(app_dir)
    link = launcher(tmp_path, "fd")
    temporary = link.with_name(".fd.tmp")
    temporary.symlink_to(tag_dir(app_dir, FD, "v9.0.0") / "bin" / "tool")
    os.replace(temporary, link)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        assert app.query_one("#banner").display is True
        assert f"gitnest switch {FD} v9.0.0" in " ".join(_static(app, "#banner").split())


async def test_help_lists_every_key(app_dir, monkeypatch) -> None:
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("question_mark")
        assert isinstance(app.screen, HelpDialog)
        text = _static(app, "#keys")
        for key, action in KEYS:
            assert f"{key}" in text and action in text
        await pilot.press("u")  # main-screen keys wait while a dialog is open
        assert isinstance(app.screen, HelpDialog)
        await pilot.press("escape")
        assert not isinstance(app.screen, HelpDialog)


async def test_layout_fits_80_by_24(app_dir, monkeypatch) -> None:
    fd_versions(app_dir)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        screen = app.screen.region
        assert screen.size == SIZE
        for selector in ("#apps", "#versions", "#details", "#log"):
            region = app.query_one(selector).region
            assert region.height > 0 and screen.contains_region(region), selector
        assert app.query_one(VersionTable).region.height >= 5
        assert app.query_one(Footer).region.bottom == SIZE[1]


async def test_no_color(app_dir, monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        assert app.no_color is True


# --- switching ------------------------------------------------------------------------


async def test_switch_and_roll_back(app_dir, tmp_path, monkeypatch) -> None:
    fd_versions(app_dir)
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD, "v9.0.0")
        await pilot.press("s")
        await _settle(pilot)

        assert runs(tmp_path, app_dir, "fd", FD, "v9.0.0")
        assert _rows(app)[:2] == [("v10.2.0", "○ installed"), ("v9.0.0", "● active")]
        assert "[+] github/sharkdp/fd v9.0.0 is now active (was v10.2.0)" in _log(app)
        assert app.selected_version().tag == "v9.0.0"  # type: ignore[union-attr]

        await _select(pilot, FD, "v10.2.0")
        await pilot.press("enter")
        await _settle(pilot)

        assert runs(tmp_path, app_dir, "fd", FD, "v10.2.0")
        assert notes.text("error") == ""


async def test_switch_refuses_with_the_reason(app_dir, monkeypatch) -> None:
    fd_versions(app_dir)
    add_record(app_dir, RIPGREP, "1.0.0", "pipx", "pipx-1", pipx_name="ripgrep")
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, RIPGREP, "1.0.0")
        await pilot.press("s")
        await _select(pilot, FD, "v10.2.0")
        await pilot.press("s")
        await _select(pilot, FD, "v10.3.0")
        await pilot.press("s")
        await _settle(pilot)

        warnings = notes.text("warning")
        assert "pipx installs cannot switch versions" in warnings
        assert "v10.2.0 is already active" in warnings
        assert "downloaded only" in warnings
        assert app.busy is None


async def test_switch_without_an_active_version_asks_for_launcher_names(app_dir, tmp_path, monkeypatch) -> None:
    install(archive(app_dir, FD, "v9.0.0"))
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "taken").write_text("another tool")
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD, "v9.0.0")
        await pilot.press("s")
        await pilot.pause()
        dialog = app.screen
        assert isinstance(dialog, LaunchersDialog)
        assert app.busy is not None
        field = dialog.query_one("#name-0")
        assert field.value == "fd"  # type: ignore[attr-defined]

        for name, reason in (("a/b", "not a valid launcher name"), ("taken", "is taken")):
            field.value = name  # type: ignore[attr-defined]
            field.focus()
            await pilot.press("enter")
            assert reason in _static(app, "#problem")
            assert isinstance(app.screen, LaunchersDialog)

        field.value = "fdx"  # type: ignore[attr-defined]
        field.focus()
        await pilot.press("enter")
        await _settle(pilot)

        assert runs(tmp_path, app_dir, "fdx", FD, "v9.0.0")
        assert "github/sharkdp/fd v9.0.0 is now active" in _log(app)
        assert notes.text("error") == ""


async def test_cancelled_launcher_names_change_nothing(app_dir, monkeypatch) -> None:
    install(archive(app_dir, FD, "v9.0.0"))
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD, "v9.0.0")
        await pilot.press("s")
        await pilot.pause()
        assert isinstance(app.screen, LaunchersDialog)
        await pilot.press("escape")
        await _settle(pilot)

        assert "stays inactive" in notes.text("error")
        assert records(app_dir, FD)[0]["link_paths"] == []
        assert app.is_running and app.busy is None


async def test_switch_error_is_shown_and_the_ui_stays_open(app_dir, tmp_path, monkeypatch) -> None:
    fd_versions(app_dir)
    link = launcher(tmp_path, "fd")
    link.unlink()
    link.write_text("another tool")
    before = records(app_dir, FD)
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD, "v9.0.0")
        await pilot.press("s")
        await _settle(pilot)

        error = notes.text("error")
        assert str(link) in error
        assert "nothing was switched" in error
        assert "Traceback" not in _log(app)
        assert "[!]" in _log(app)
        assert records(app_dir, FD) == before
        assert app.is_running and app.busy is None
        assert [state for _tag, state in _rows(app)][:2] == ["● active", "○ installed"]


# --- uninstalling ---------------------------------------------------------------------


async def test_uninstall_the_active_version_promotes_the_other(app_dir, tmp_path, monkeypatch) -> None:
    fd_versions(app_dir)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD, "v10.2.0")
        await pilot.press("u")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        lines = _static(app, "#lines")
        assert "github/sharkdp/fd v10.2.0" in lines and "active" in lines
        await pilot.press("y")
        await _settle(pilot)

        assert not tag_dir(app_dir, FD, "v10.2.0").exists()
        assert runs(tmp_path, app_dir, "fd", FD, "v9.0.0")
        assert _rows(app)[0] == ("v9.0.0", "● active")
        log_text = _log(app)
        assert "Uninstalled github/sharkdp/fd v10.2.0" in log_text
        assert "github/sharkdp/fd v9.0.0 is now active" in log_text


async def test_cancelled_dialogs_remove_nothing(app_dir, monkeypatch) -> None:
    fd_versions(app_dir)
    before = records(app_dir, FD)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD, "v9.0.0")
        await pilot.press("u")
        await pilot.press("n")
        await pilot.press("U")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        await pilot.press("escape")
        await pilot.press("c")
        await _settle(pilot)
        assert isinstance(app.screen, ConfirmDialog)
        await pilot.press("enter")  # Cancel has the focus
        await _settle(pilot)

        assert records(app_dir, FD) == before
        assert tag_dir(app_dir, FD, "v10.3.0").exists()
        assert not isinstance(app.screen, ConfirmDialog)


async def test_uninstall_the_app(app_dir, tmp_path, monkeypatch) -> None:
    fd_versions(app_dir)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD)
        await pilot.press("U")
        await pilot.pause()
        lines = _static(app, "#lines")
        assert "v10.2.0" in lines and "v9.0.0" in lines and "v10.3.0" not in lines
        await pilot.press("y")
        await _settle(pilot)

        assert records(app_dir, FD) == []
        assert not launcher(tmp_path, "fd").exists()
        assert _rows(app) == [("v10.3.0", "↓ downloaded")]


async def test_uninstall_pipx_writes_nothing_outside_the_ui(app_dir, monkeypatch, capfd) -> None:
    add_record(app_dir, RIPGREP, "1.0.0", "pipx", "pipx-1", pipx_name="ripgrep")
    calls: list[list[str]] = []

    def pipx(command: list[str]) -> tuple[int, int, str]:
        calls.append(command)
        return 4242, 0, "uninstalled ripgrep!"

    monkeypatch.setattr(utils, "_run_process_output", pipx)
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, RIPGREP, "1.0.0")
        await pilot.press("u", "y")
        await _settle(pilot)

        assert calls and "uninstall" in calls[0]
        assert records(app_dir, RIPGREP) == []
        assert "Uninstalled github/BurntSushi/ripgrep 1.0.0" in _log(app)
    captured = capfd.readouterr()
    assert "uninstalled ripgrep" not in captured.out + captured.err
    assert "Uninstalled" not in captured.out + captured.err


async def test_system_package_handoff_copy_and_confirm(app_dir, monkeypatch) -> None:
    add_record(app_dir, FD, "v1.0.0", "system_package", "deb-1", package_name="fd-find", package_manager="apt")
    installed = {"fd-find": ("1.0.0",)}
    monkeypatch.setattr(syspkg, "installed_versions", lambda package, kind: installed.get(package, ()))
    app, notes = _app(monkeypatch)
    copied: list[str] = []
    monkeypatch.setattr(app, "copy_to_clipboard", copied.append)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD, "v1.0.0")
        await pilot.press("u")
        await _settle(pilot)
        assert isinstance(app.screen, HandoffDialog)
        command = _static(app, "#command")
        assert command.startswith("sudo apt remove fd-find && gitnest uninstall --confirm github/sharkdp/fd --id deb-1")

        await pilot.press("c")
        assert copied == [command]
        await pilot.press("f")
        await _settle(pilot)
        assert "still installed" in notes.text("error")
        assert len(records(app_dir, FD)) == 1

        installed.clear()
        await pilot.press("u")
        await _settle(pilot)
        await pilot.press("f")
        await _settle(pilot)
        assert records(app_dir, FD) == []
        assert "Uninstalled github/sharkdp/fd v1.0.0" in _log(app)


# --- downloads ------------------------------------------------------------------------


async def test_delete_a_downloaded_only_version(app_dir, monkeypatch) -> None:
    fd_versions(app_dir)
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD, "v9.0.0")
        await pilot.press("x")
        assert "is installed; press u" in notes.text("warning")

        await _select(pilot, FD, "v10.3.0")
        await pilot.press("x")
        await _settle(pilot)
        assert isinstance(app.screen, ConfirmDialog)
        lines = _static(app, "#lines")
        assert "v10.3.0" in lines and "B" in lines and "total, 1 path(s)" in lines
        await pilot.press("y")
        await _settle(pilot)

        assert not tag_dir(app_dir, FD, "v10.3.0").exists()
        assert "Freed" in _log(app)
        assert [tag for tag, _state in _rows(app)] == ["v10.2.0", "v9.0.0"]


async def test_clean_the_app(app_dir, monkeypatch) -> None:
    fd_versions(app_dir)
    archive(app_dir, FD, "v10.4.0")
    app, notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD)
        await pilot.press("c")
        await _settle(pilot)
        lines = _static(app, "#lines")
        assert "v10.3.0" in lines and "v10.4.0" in lines and "total, 2 path(s)" in lines
        await pilot.press("y")
        await _settle(pilot)

        assert not tag_dir(app_dir, FD, "v10.3.0").exists()
        assert tag_dir(app_dir, FD, "v9.0.0").exists()
        assert "Freed" in _log(app) and "in 2 path(s)" in _log(app)

        await pilot.press("c")
        await _settle(pilot)
        assert f"Nothing to clean for {FD}." in notes.text()
        assert not isinstance(app.screen, ConfirmDialog)


# --- background operations ------------------------------------------------------------


async def test_a_second_action_is_refused_while_one_runs(app_dir, monkeypatch) -> None:
    fd_versions(app_dir)
    app, notes = _app(monkeypatch)
    release = threading.Event()
    done: list[str] = []

    async with app.run_test(size=SIZE) as pilot:
        await _select(pilot, FD, "v9.0.0")
        app.run_operation("Waiting for a slow disk", lambda: release.wait(5) and "ok", done.append)
        await pilot.pause()
        assert "Waiting for a slow disk" in str(app.query_one("#log", RichLog).border_subtitle)

        await pilot.press("s", "q")
        assert notes.text("warning").count("Wait: Waiting for a slow disk is still running.") == 2
        assert app.is_running

        release.set()
        await _settle(pilot)
        assert done == ["ok"]
        assert app.busy is None
        assert app.query_one("#log", RichLog).border_subtitle == ""


async def test_quit(app_dir, monkeypatch) -> None:
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("q")
        await pilot.pause()
    assert app.return_code == 0


def test_run_routes_log_records_to_the_pane_and_restores_stderr_afterwards(monkeypatch, capsys) -> None:
    from gitnest import tui

    seen: list[logging.Handler] = []

    def run(self: GitnestApp) -> None:
        seen.extend(logging.getLogger().handlers)
        logging.getLogger("gitnest.test").warning("inside the UI")

    monkeypatch.setattr(GitnestApp, "run", run)
    tui.run()

    assert [type(handler) for handler in seen] == [tui_app.PaneHandler]
    assert capsys.readouterr() == ("", "")
    logging.getLogger("gitnest.test").warning("after the UI")
    assert "after the UI" in capsys.readouterr().err



async def test_details_show_the_verification_of_a_version(app_dir, tmp_path, monkeypatch) -> None:
    fd_versions(app_dir)  # recorded unverified, with their digests
    data = yaml.safe_load((app_dir / "installs.yaml").read_text())
    for record in data["repos"][FD]["installs"]:
        if record["tag"] == "v9.0.0":  # as written by an earlier gitnest
            for key in ("sha256", "digest_source", "checksum_file"):
                record.pop(key)
        else:
            record.update(digest_source="forge")
    (app_dir / "installs.yaml").write_text(yaml.safe_dump(data))
    app, _notes = _app(monkeypatch)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        await pilot.press("down", "down", "down", "enter")
        assert "Verification: verified (forge)  SHA-256 " in _static(app, "#details")
        await pilot.press("down")
        assert "Verification: unknown" in _static(app, "#details")
