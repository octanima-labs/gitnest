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

from gitnest import check_install_options, install
from gitnest.digests import Verification, file_sha256
from gitnest.tui import model
from gitnest.tui.model import (
    ACTIVE,
    DOWNLOAD,
    DOWNLOADED,
    INSTALL,
    INSTALLED,
    MISSING,
    SIDE_BY_SIDE,
    SWITCH,
    UPDATE,
    AppView,
    PanelState,
    VersionView,
    checks_as_update,
    clean_problem,
    delete_problem,
    display_path,
    error_text,
    filter_apps,
    load_model,
    offered_actions,
    origin_label,
    panel_transition,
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
    code = "import sys, gitnest.tui.model, gitnest.__main__; sys.exit('textual' in sys.modules)"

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


def test_apps_are_grouped_like_gitnest_list(app_dir) -> None:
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

    assert f"gitnest switch {FD} v9.0.0" in note


def test_empty_app_dir(app_dir) -> None:
    listing = load_model()

    assert listing.apps == ()
    assert "gitnest install -D PROVIDER/OWNER/REPO" in model.EMPTY_MESSAGE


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
    error.add_note("Retry with: gitnest switch fd v1")
    response = requests.Response()
    response.status_code = 404
    response.url = "https://api.github.com/repos/sharkdp/fd/releases/tags/v9"
    response.request = requests.Request("GET", response.url).prepare()
    http_error = requests.HTTPError("404 Client Error", response=response)

    assert error_text(error) == "Switch failed\nRetry with: gitnest switch fd v1"
    assert error_text(RuntimeError()) == "RuntimeError"
    assert error_text(http_error).startswith("Not found on github")


def test_display_path_shortens_home(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    assert display_path(tmp_path / ".local" / "bin" / "fd") == str(Path("~", ".local", "bin", "fd"))
    assert display_path(Path("/opt/fd")) == str(Path("/opt/fd"))


# --- install panel --------------------------------------------------------------------

REPORT = {"release": "v3", "result": "selected", "selected": "fd.zip"}
PIPX_ONLY = VersionView(tag="v1", state=INSTALLED, kind="pipx", install_id="p")
VENV_WHEEL = VersionView(tag="v1", state=INSTALLED, kind="python_wheel", install_id="w")
DEB = VersionView(tag="v1", state=INSTALLED, kind="system_package", install_id="d")


@pytest.mark.parametrize(
    ("versions", "report", "asset", "actions", "notice"),
    [
        ((), REPORT, "fd.zip", (DOWNLOAD, INSTALL), None),
        ((ACTIVE_V2, INSTALLED_V1), REPORT, "fd.zip", (DOWNLOAD, UPDATE, SIDE_BY_SIDE), None),
        ((INSTALLED_V1,), REPORT, "fd.zip", (DOWNLOAD, UPDATE, SIDE_BY_SIDE), None),
        ((PIPX_ONLY,), REPORT, "fd.zip", (DOWNLOAD, UPDATE), None),
        ((DEB,), REPORT, "fd.zip", (DOWNLOAD, UPDATE), None),
        ((VENV_WHEEL,), REPORT, "fd.zip", (DOWNLOAD, INSTALL), None),
        ((ACTIVE_V2, INSTALLED_V1), {**REPORT, "release": "v1"}, "fd.zip", (DOWNLOAD, SWITCH), "installed but inactive"),
        ((ACTIVE_V2, INSTALLED_V1), {**REPORT, "release": "v2"}, "fd.zip", (), "installed and active"),
        ((ACTIVE_V2, MISSING_V0), {**REPORT, "release": "v0"}, "fd.zip", (), "directory is gone"),
        ((PIPX_ONLY,), {**REPORT, "release": "v1"}, "fd.zip", (), "already installed as a pipx install"),
        ((), {**REPORT, "result": "no_match", "selected": None}, None, (), "No asset fits"),
        ((), {**REPORT, "result": "ambiguous", "selected": None}, None, (), "pick one"),
        ((), {**REPORT, "result": "ambiguous", "selected": None}, "fd-b.zip", (DOWNLOAD, INSTALL), None),
    ],
)
def test_offered_actions(versions, report, asset, actions, notice) -> None:
    offer = offered_actions(report, _app(*versions) if versions else None, asset)

    assert offer.actions == actions
    assert (offer.notice is None) if notice is None else notice in str(offer.notice)


def test_offered_actions_compare_tag_directory_names() -> None:
    nested = VersionView(tag="release-1.0", state=ACTIVE, kind="archive", install_id="n", switchable=True)

    assert offered_actions({**REPORT, "release": "release/1.0"}, _app(nested), "fd.zip").actions == ()


def test_checks_as_update() -> None:
    assert checks_as_update(None) is False
    assert checks_as_update(_app(DOWNLOADED_V3)) is False
    assert checks_as_update(_app(ACTIVE_V2, INSTALLED_V1)) is True
    assert checks_as_update(_app(VENV_WHEEL)) is False


def test_panel_transitions() -> None:
    state = PanelState.EDITING
    for event, expected in (
        ("check", PanelState.CHECKING),
        ("checked", PanelState.CHECKED),
        ("run", PanelState.RUNNING),
        ("cancelled", PanelState.CHECKED),
        ("run", PanelState.RUNNING),
        ("done", PanelState.DONE),
        ("edit", PanelState.EDITING),
        ("check", PanelState.CHECKING),
        ("failed", PanelState.FAILED),
        ("check", PanelState.CHECKING),
    ):
        state = panel_transition(state, event)
        assert state == expected

    for state, event in (
        (PanelState.EDITING, "run"),
        (PanelState.RUNNING, "edit"),
        (PanelState.CHECKING, "check"),
        (PanelState.DONE, "run"),
    ):
        with pytest.raises(ValueError, match="cannot"):
            panel_transition(state, event)


@pytest.mark.parametrize(
    ("target", "options", "message"),
    [
        ("github/OWNER/REPO/.zip", {"ext": ".tar.gz"}, "its selector already sets the asset kind"),
        ("github/OWNER/REPO/v1/*musl*", {"ext": ".tar.gz"}, "its selector already sets the asset kind"),
        (None, {"pipx_suffix": "-dev"}, "--suffix can only be used with --pipx"),
        (
            "https://github.com/o/r/releases/download/v1/tool.zip",
            {"filters": ("musl",)},
            "cannot be used with a URL that names a file",
        ),
        ("https://github.com/o/r/commit/abc123", {}, "Commit URLs cannot be installed"),
    ],
)
def test_install_options_rejected_with_the_cli_messages(target, options, message) -> None:
    with pytest.raises(ValueError, match=message):
        check_install_options(target, **options)


def test_install_options_accepted() -> None:
    check_install_options("github/OWNER/REPO", ext=".zip", filters=("musl",), pipx=True, pipx_suffix="-dev")
    check_install_options("github/OWNER/REPO/v1/.zip")


# --- verification ---------------------------------------------------------------------

BLOCKED = {"source": None, "checksum_file": None, "expected": None, "required": True, "blocked": True}


def test_required_digest_without_a_source_withholds_downloads_and_installs() -> None:
    offer = offered_actions({**REPORT, "digest": BLOCKED}, _app(ACTIVE_V2, INSTALLED_V1), "fd.zip")

    assert offer.actions == ()
    assert "verification is required" in str(offer.notice)


def test_required_digest_keeps_switch_available() -> None:
    offer = offered_actions({**REPORT, "release": "v1", "digest": BLOCKED}, _app(ACTIVE_V2, INSTALLED_V1), "fd.zip")

    assert offer.actions == (SWITCH,)
    assert "installed but inactive" in str(offer.notice) and "Require digest" in str(offer.notice)


def test_digest_line_names_the_source() -> None:
    forge = {"source": "forge", "checksum_file": None, "expected": "a" * 64, "required": False, "blocked": False}
    sums = {**forge, "source": "checksum-file", "checksum_file": "SHA256SUMS"}

    assert model.digest_line(forge) == f"Digest: forge ({'a' * 64})"
    assert model.digest_line(sums) == f"Digest: checksum-file SHA256SUMS ({'a' * 64})"
    assert "would be unverified" in str(model.digest_line({**forge, "expected": None, "source": None}))
    assert "blocks" in str(model.digest_line(BLOCKED))
    assert model.digest_line(None) is None


def test_versions_carry_their_verification(app_dir) -> None:
    path = archive(app_dir, FD, "v1.0.0")
    digest = file_sha256(path)
    install(path, no_links=True, sha256=digest)

    assert _version(_fd(app_dir), "v1.0.0").verification == Verification("verified", "user", None, digest)
