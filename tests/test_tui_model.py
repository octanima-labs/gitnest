"""View model of the terminal UI, built from real APP_DIR trees, and its action rules."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import requests
from tui_support import (
    FD,
    RIPGREP,
    add_record,
    archive,
    fd_versions,
    isolate,
    launcher,
    tag_dir,
)

from gtr import install
from gtr.tui import model
from gtr.tui.model import (
    ACTIVE,
    DOWNLOADED,
    INSTALLED,
    MISSING,
    AppView,
    VersionView,
    clean_problem,
    delete_problem,
    display_path,
    error_text,
    filter_apps,
    load_model,
    origin_label,
    switch_problem,
    uninstall_app_problem,
    uninstall_problem,
)


@pytest.fixture
def app_dir(monkeypatch, tmp_path) -> Path:
    return isolate(monkeypatch, tmp_path)


def _fd(app_dir: Path) -> AppView:
    found = load_model().app(FD)
    assert found is not None
    return found


def _version(app: AppView, tag: str) -> VersionView:
    return next(version for version in app.versions if version.tag == tag)


def test_model_and_cli_do_not_import_textual() -> None:
    code = "import sys, gtr.tui.model, gtr.__main__; sys.exit('textual' in sys.modules)"

    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_versions_have_states_newest_installed_first_then_downloads(app_dir, tmp_path) -> None:
    fd_versions(app_dir)

    app = _fd(app_dir)

    assert [(version.tag, version.state) for version in app.versions] == [
        ("v10.2.0", ACTIVE),
        ("v9.0.0", INSTALLED),
        ("v10.3.0", DOWNLOADED),
    ]
    active = _version(app, "v10.2.0")
    assert active.launchers == (launcher(tmp_path, "fd"),)
    assert active.kind == "archive"
    assert active.switchable
    assert active.install_id is not None
    assert active.path == tag_dir(app_dir, FD, "v10.2.0")
    assert _version(app, "v9.0.0").launchers == ()
    downloaded = _version(app, "v10.3.0")
    assert (downloaded.install_id, downloaded.installed, downloaded.path) == (None, False, tag_dir(app_dir, FD, "v10.3.0"))
    assert app.active == active
    assert [version.tag for version in app.installed] == ["v10.2.0", "v9.0.0"]


def test_apps_are_grouped_like_gtr_list(app_dir) -> None:
    fd_versions(app_dir)
    archive(app_dir, RIPGREP, "14.1.0")

    listing = load_model()

    assert [(app.provider, app.owner, app.repo) for app in listing.apps] == [
        ("github", "BurntSushi", "ripgrep"),
        ("github", "sharkdp", "fd"),
    ]
    assert listing.app_dir == app_dir
    assert listing.notes == ()


def test_missing_destination(app_dir) -> None:
    install(archive(app_dir, FD, "v9.0.0"))
    shutil.rmtree(tag_dir(app_dir, FD, "v9.0.0"))

    [version] = _fd(app_dir).versions

    assert version.state == MISSING
    assert version.installed


def test_origin_and_channel_come_from_the_record(app_dir) -> None:
    add_record(
        app_dir,
        FD,
        "v1.0.0",
        "archive",
        "rec-1",
        origin="https://github.com/sharkdp/fd/releases/download/v1.0.0/fd.zip",
        selection={"channel": "prerelease", "ext": None},
    )

    [version] = _fd(app_dir).versions

    assert version.origin == "https://github.com/sharkdp/fd/releases/download/v1.0.0/fd.zip"
    assert version.channel == "prerelease"
    assert origin_label(version.origin) == "github.com"
    assert origin_label("vendor portal") == "vendor portal"
    assert origin_label(None) == ""


def test_system_package_and_pipx_versions(app_dir) -> None:
    add_record(app_dir, FD, "v1.0.0", "system_package", "deb-1", package_name="fd-find", package_manager="apt")
    add_record(app_dir, RIPGREP, "1.0.0", "pipx", "pipx-1", pipx_name="ripgrep")

    listing = load_model()
    [package] = _fd(app_dir).versions
    [pipx] = listing.app(RIPGREP).versions  # type: ignore[union-attr]

    assert (package.state, package.system_package, package.package_name, package.switchable) == (
        INSTALLED, True, "fd-find", False,
    )
    assert (pipx.state, pipx.kind, pipx.switchable) == (INSTALLED, "pipx", False)


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
def test_interrupted_switch_notes(app_dir, tmp_path) -> None:
    fd_versions(app_dir)
    link = launcher(tmp_path, "fd")
    temporary = link.with_name(".fd.tmp")
    temporary.symlink_to(tag_dir(app_dir, FD, "v9.0.0") / "bin" / "tool")
    os.replace(temporary, link)

    [note] = load_model().notes

    assert f"gtr switch {FD} v9.0.0" in note


def test_empty_app_dir(app_dir) -> None:
    listing = load_model()

    assert listing.apps == ()
    assert "gtr install -D PROVIDER/OWNER/REPO" in model.EMPTY_MESSAGE


def test_downloaded_directory_of_an_installed_tag_is_not_a_second_version(app_dir) -> None:
    install(archive(app_dir, FD, "v9.0.0"), keep_source=True)

    assert [version.state for version in _fd(app_dir).versions] == [INSTALLED]


def test_filter_matches_any_part_ignoring_case() -> None:
    apps = tuple(
        AppView(repo_key=key, provider=key.split("/")[0], owner=key.split("/")[1], repo=key.split("/")[2], versions=())
        for key in (FD, RIPGREP, "gitlab/gitlab-org/cli")
    )

    assert [app.repo_key for app in filter_apps(apps, "rip")] == [RIPGREP]
    assert [app.repo_key for app in filter_apps(apps, "BURNT")] == [RIPGREP]
    assert [app.repo_key for app in filter_apps(apps, "gitlab/")] == ["gitlab/gitlab-org/cli"]
    assert filter_apps(apps, "") == apps
    assert filter_apps(apps, "  ") == apps
    assert filter_apps(apps, "zzz") == ()


# --- availability rules -------------------------------------------------------------


def _app(*versions: VersionView) -> AppView:
    return AppView(repo_key=FD, provider="github", owner="sharkdp", repo="fd", versions=versions)


ACTIVE_V2 = VersionView(tag="v2", state=ACTIVE, kind="archive", install_id="a", switchable=True)
INSTALLED_V1 = VersionView(tag="v1", state=INSTALLED, kind="archive", install_id="b", switchable=True)
DOWNLOADED_V3 = VersionView(tag="v3", state=DOWNLOADED, kind="archive", path=Path("v3"))
MISSING_V0 = VersionView(tag="v0", state=MISSING, kind="archive", install_id="c", switchable=True, path=Path("gone"))
PIPX_V1 = VersionView(tag="v1", state=INSTALLED, kind="pipx", install_id="p")
PIPX_ACTIVE = VersionView(tag="v0", state=ACTIVE, kind="pipx", install_id="q")


@pytest.mark.parametrize(
    ("versions", "target", "reason"),
    [
        ((ACTIVE_V2, INSTALLED_V1), INSTALLED_V1, None),
        ((INSTALLED_V1,), INSTALLED_V1, None),
        ((ACTIVE_V2, INSTALLED_V1), ACTIVE_V2, "is already active"),
        ((ACTIVE_V2, DOWNLOADED_V3), DOWNLOADED_V3, "downloaded only"),
        ((ACTIVE_V2, MISSING_V0), MISSING_V0, "is missing"),
        ((ACTIVE_V2, PIPX_V1), PIPX_V1, "pipx installs cannot switch versions"),
        ((PIPX_ACTIVE, INSTALLED_V1), INSTALLED_V1, "is a pipx install"),
    ],
)
def test_switch_rule(versions, target, reason) -> None:
    problem = switch_problem(_app(*versions), target)

    assert problem is None if reason is None else reason in str(problem)


def test_uninstall_rules() -> None:
    app = _app(ACTIVE_V2, INSTALLED_V1, DOWNLOADED_V3, MISSING_V0)

    assert uninstall_problem(app, ACTIVE_V2) is None
    assert uninstall_problem(app, MISSING_V0) is None
    assert "press x" in str(uninstall_problem(app, DOWNLOADED_V3))
    assert uninstall_app_problem(app) is None
    assert "no installed versions" in str(uninstall_app_problem(_app(DOWNLOADED_V3)))


def test_delete_and_clean_rules() -> None:
    app = _app(ACTIVE_V2, DOWNLOADED_V3)

    assert delete_problem(app, DOWNLOADED_V3) is None
    assert "press u" in str(delete_problem(app, ACTIVE_V2))
    assert clean_problem(app) is None
    assert "no directories on disk" in str(clean_problem(_app(MISSING_V0)))


def test_error_text_has_notes_and_http_explanations() -> None:
    error = ValueError("Switch failed")
    error.add_note("Retry with: gtr switch fd v1")
    response = requests.Response()
    response.status_code = 404
    response.url = "https://api.github.com/repos/sharkdp/fd/releases/tags/v9"
    response.request = requests.Request("GET", response.url).prepare()
    http_error = requests.HTTPError("404 Client Error", response=response)

    assert error_text(error) == "Switch failed\nRetry with: gtr switch fd v1"
    assert error_text(RuntimeError()) == "RuntimeError"
    assert error_text(http_error).startswith("Not found on github")


def test_display_path_shortens_home(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    assert display_path(tmp_path / ".local" / "bin" / "fd") == str(Path("~", ".local", "bin", "fd"))
    assert display_path(Path("/opt/fd")) == str(Path("/opt/fd"))
