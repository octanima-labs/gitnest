"""Library hooks for front ends: the reporter, the launcher chooser, expect_asset, and local file checks."""

from __future__ import annotations

import io
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import responses
from tui_support import (
    FD,
    RIPGREP,
    archive,
    download_calls,
    isolate,
    launcher,
    records,
    serve_release,
    tag_dir,
    zip_bytes,
)

from gitnest import (
    check_install_source,
    install,
    install_from_url,
    resolve_install_url,
    ui,
    update,
    utils,
)
from gitnest.remotes import parse_from_target


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class Handle:
    def __init__(self, cancel_after: int | None) -> None:
        self.received = 0
        self.cancel_after = cancel_after

    def advance(self, count: int) -> None:
        self.received += count

    @property
    def cancelled(self) -> bool:
        return self.cancel_after is not None and self.received >= self.cancel_after


class Recorder:
    """A reporter that records everything gitnest reports."""

    def __init__(self, cancel_after: int | None = None) -> None:
        self.progress_calls: list[tuple[str, int | None, bool]] = []
        self.handles: list[Handle] = []
        self.spinners: list[str] = []
        self.lines: list[str] = []
        self.cancel_after = cancel_after

    @contextmanager
    def progress(self, description: str, total: int | None, cancellable: bool) -> Iterator[Handle]:
        self.progress_calls.append((description, total, cancellable))
        handle = Handle(self.cancel_after if cancellable else None)
        self.handles.append(handle)
        yield handle

    @contextmanager
    def spinner(self, description: str) -> Iterator[None]:
        self.spinners.append(description)
        yield

    def process_output(self, line: str) -> None:
        self.lines.append(line)


@pytest.fixture
def app_dir(monkeypatch, tmp_path) -> Path:
    return isolate(monkeypatch, tmp_path)


# --- reporter -------------------------------------------------------------------------


def test_reporter_receives_progress_and_spinners_without_configure(capsys) -> None:
    recorder = Recorder()

    with ui.use_reporter(recorder):
        with ui.progress_bytes("file.zip", 10) as advance:
            advance(4)
            advance(6)
        with ui.spinner("Querying api.github.com"):
            pass
    with ui.progress_bytes("after", 1) as advance:
        advance(1)

    assert recorder.progress_calls == [("file.zip", 10, False)]
    assert recorder.handles[0].received == 10
    assert recorder.spinners == ["Querying api.github.com"]
    assert ui.current_reporter() is None
    assert capsys.readouterr() == ("", "")


def test_cancellable_progress_raises_once_cancelled() -> None:
    recorder = Recorder(cancel_after=5)

    with (
        ui.use_reporter(recorder),
        pytest.raises(ui.Cancelled, match="Cancelled big.zip"),
        ui.progress_bytes("big.zip", 100, cancellable=True) as advance,
    ):
        advance(3)
        advance(3)
        pytest.fail("advance() should have raised")


@pytest.mark.parametrize(
    "question",
    [lambda: ui.ask("Launcher name"), lambda: ui.choose("Pick an asset", ["a"]), lambda: ui.confirm("Delete?")],
)
def test_questions_raise_naming_the_question_under_a_reporter(monkeypatch, question) -> None:
    monkeypatch.setattr("sys.stdin", _TTY("1\n"))

    with ui.use_reporter(Recorder()), pytest.raises(RuntimeError, match="cannot ask on the terminal") as exc:
        question()

    assert any(text in str(exc.value) for text in ("Launcher name", "Pick an asset", "Delete?"))


# --- process output -------------------------------------------------------------------

CHILD = [
    sys.executable,
    "-c",
    (
        "import sys\nprint('out line')\nprint('err line', file=sys.stderr)\n"
        "try:\n    input()\nexcept EOFError:\n    print('stdin closed')\n"
    ),
]


@pytest.mark.parametrize("runner", [utils._run_process, utils._run_installer])
def test_process_output_goes_to_the_reporter_with_stdin_closed(monkeypatch, capfd, runner) -> None:
    monkeypatch.setattr("sys.stdin", _TTY(""))
    recorder = Recorder()

    with ui.use_reporter(recorder):
        _pid, exit_code = runner(CHILD)

    assert exit_code == 0
    assert sorted(recorder.lines) == ["err line", "out line", "stdin closed"]  # stdout is block-buffered
    assert len(recorder.spinners) == 1 and "Running python" in recorder.spinners[0]
    captured = capfd.readouterr()
    assert "out line" not in captured.out + captured.err


def test_captured_process_output_also_reaches_the_reporter() -> None:
    recorder = Recorder()

    with ui.use_reporter(recorder):
        _pid, exit_code, output = utils._run_process_output(CHILD)

    assert exit_code == 0
    assert "out line" in output
    assert sorted(recorder.lines) == ["err line", "out line", "stdin closed"]


def test_without_a_reporter_process_output_still_goes_to_stderr(capfd) -> None:
    _pid, exit_code = utils._run_process(CHILD[:2] + ["print('to stderr')"])

    assert exit_code == 0
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "to stderr" in captured.err


# --- cancelling downloads -------------------------------------------------------------


@responses.activate
def test_cancelled_download_leaves_no_file_and_no_record(app_dir, tmp_path) -> None:
    body = b"x" * (3 * 1024 * 1024)
    serve_release(FD, "v10.3.0", {"fd-x86_64-unknown-linux-gnu.tar.gz": body})

    with ui.use_reporter(Recorder(cancel_after=1)), pytest.raises(ui.Cancelled):
        install_from_url(FD)

    assert list(tag_dir(app_dir, FD, "v10.3.0").iterdir()) == []
    assert not (app_dir / "installs.yaml").exists()


# --- launcher chooser -----------------------------------------------------------------


def test_install_asks_the_chooser_instead_of_the_terminal(app_dir, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", _TTY(""))  # a terminal question would hit EOF
    calls: list[tuple[Path, list[Path], str]] = []

    def chooser(destination, candidates, repo):
        calls.append((destination, list(candidates), repo))
        return [("fdx", candidates[0])]

    info = install(archive(app_dir, FD, "v1"), choose_links=chooser)

    destination = tag_dir(app_dir, FD, "v1")
    assert calls == [(destination, [destination / "bin" / "tool"], "fd")]
    assert info.link_paths == (launcher(tmp_path, "fdx"),)


def test_chooser_returning_nothing_installs_without_launchers(app_dir, monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", _TTY(""))

    info = install(archive(app_dir, FD, "v1"), choose_links=lambda *_args: ())

    assert info.link_paths == ()
    assert records(app_dir, FD)[0]["link_paths"] == []


def test_chooser_names_are_checked_like_link_names(app_dir, tmp_path) -> None:
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "taken").write_text("another tool")
    source = archive(app_dir, FD, "v1")

    with pytest.raises(FileExistsError, match="taken"):
        install(source, choose_links=lambda _destination, candidates, _repo: [("taken", candidates[0])])
    with pytest.raises(ValueError, match="launcher name"):
        install(source, choose_links=lambda _destination, candidates, _repo: [("a/b", candidates[0])])

    assert records(app_dir, FD) == []
    assert source.exists()


def test_update_without_an_active_version_asks_the_chooser(app_dir, tmp_path) -> None:
    install(archive(app_dir, FD, "v1"), no_links=True)
    asked: list[str] = []

    def chooser(_destination, candidates, repo):
        asked.append(repo)
        return [("fd", candidates[0])]

    result = update(archive(app_dir, FD, "v2"), choose_links=chooser)

    assert asked == ["fd"]
    assert result.install.link_paths == (launcher(tmp_path, "fd"),)


def test_update_moving_launchers_never_asks(app_dir) -> None:
    install(archive(app_dir, FD, "v1"), links=(("fd", "bin/tool"),))

    def chooser(*_args):
        pytest.fail("the chooser must not be asked when launchers move")

    result = update(archive(app_dir, FD, "v2"), choose_links=chooser)

    assert result.switch is not None and result.switch.tag == "v2"


@responses.activate
def test_install_from_url_passes_the_chooser(app_dir, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", _TTY(""))
    serve_release(RIPGREP, "14.1.0", {"ripgrep-14.1.0-x86_64-unknown-linux-gnu.zip": zip_bytes(tmp_path, "14.1.0", "rg")})

    result = install_from_url(RIPGREP, choose_links=lambda _d, candidates, _r: [("rg", candidates[0])])

    assert result.install is not None
    assert result.install.link_paths == (launcher(tmp_path, "rg"),)


# --- expect_asset ---------------------------------------------------------------------

TIED = {
    "tool-a-x86_64-linux.zip": b"",
    "tool-b-x86_64-linux.zip": b"",
}


@responses.activate
def test_expect_asset_settles_a_tie(app_dir, tmp_path) -> None:
    assets = {name: zip_bytes(tmp_path, "v1", "bin/tool") for name in TIED}
    serve_release(FD, "v1", assets)
    assert resolve_install_url(FD).outcome == "ambiguous"

    result = install_from_url(FD, no_links=True, expect_asset="tool-b-x86_64-linux.zip")

    assert result.download.filename == "tool-b-x86_64-linux.zip"
    assert download_calls(FD) == ["https://api.github.com/repos/sharkdp/fd/releases/assets/v1/tool-b-x86_64-linux.zip"]


@responses.activate
def test_expect_asset_matching_the_selection_installs_it(app_dir, tmp_path) -> None:
    serve_release(FD, "v1", {"fd-x86_64-unknown-linux-gnu.zip": zip_bytes(tmp_path, "v1")})

    result = install_from_url(FD, no_links=True, expect_asset="fd-x86_64-unknown-linux-gnu.zip")

    assert result.install is not None


@responses.activate
def test_expect_asset_that_changed_raises_before_downloading(app_dir, tmp_path) -> None:
    serve_release(FD, "v2", {"fd-x86_64-unknown-linux-gnu.zip": zip_bytes(tmp_path, "v2")})

    with pytest.raises(ValueError, match="changed since the check.*Check again"):
        install_from_url(FD, expect_asset="fd-v1-x86_64-unknown-linux-gnu.zip")

    assert download_calls(FD) == []
    assert not (app_dir / "installs.yaml").exists()


# --- local file checks ----------------------------------------------------------------


def test_check_trusted_source(app_dir) -> None:
    source = check_install_source(archive(app_dir, FD, "v1"))

    assert (source.repo_key, source.tag, source.kind, source.system_package) == (FD, "v1", "archive", False)
    assert source.destination == tag_dir(app_dir, FD, "v1")


def test_check_untrusted_direct_appimage(app_dir, tmp_path) -> None:
    path = tmp_path / "downloads" / "tool-1.2-x86_64.AppImage"
    path.parent.mkdir()
    path.write_bytes(b"appimage")

    source = check_install_source(path, untrusted=True, provider="direct", owner="acme", repo="tool", tag="1.2")

    assert (source.repo_key, source.kind) == ("direct/acme/tool", "appimage")
    assert source.destination == tag_dir(app_dir, "direct/acme/tool", "1.2")
    assert not source.destination.exists()


def test_check_reports_system_packages_and_pipx(app_dir, tmp_path) -> None:
    deb = tag_dir(app_dir, FD, "v1") / "fd_1.0_amd64.deb"
    deb.parent.mkdir(parents=True)
    deb.write_bytes(b"deb")
    wheel = tag_dir(app_dir, FD, "v1") / "fd-1.0-py3-none-any.whl"
    wheel.write_bytes(b"whl")

    assert check_install_source(deb).system_package
    assert check_install_source(wheel, pipx=True).kind == "pipx"
    with pytest.raises(ValueError, match="wheel"):
        check_install_source(wheel)


@pytest.mark.parametrize(
    ("name", "kwargs", "message"),
    [
        ("missing.zip", {}, "File not found"),
        ("outside.zip", {}, "outside APP_DIR"),
        ("tool-aarch64-apple-darwin.zip", {"untrusted": True, "provider": "direct", "owner": "a", "repo": "b", "tag": "1"}, "not for this machine"),
        ("tool.zip", {"untrusted": True, "provider": "nope", "owner": "a", "repo": "b", "tag": "1"}, "Unknown provider"),
    ],
)
def test_check_rejects_like_install(app_dir, tmp_path, name, kwargs, message) -> None:
    path = tmp_path / name
    if name != "missing.zip":
        path.write_bytes(b"zip")

    with pytest.raises(ValueError, match=message):
        check_install_source(path, **kwargs)


def test_check_platform_can_be_ignored(app_dir, tmp_path) -> None:
    path = tmp_path / "tool-aarch64-apple-darwin.zip"
    path.write_bytes(b"zip")

    source = check_install_source(
        path, untrusted=True, provider="direct", owner="a", repo="b", tag="1", ignore_platform=True
    )

    assert source.kind == "archive"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("direct/acme/tool/1.2", ("direct", "acme", "tool", "1.2")),
        ("github/sharkdp/fd/v10.3.0", ("github", "sharkdp", "fd", "v10.3.0")),
        ("gitlab/group/sub/project/-/v1", ("gitlab", "group/sub", "project", "v1")),
    ],
)
def test_parse_from_target(text, expected) -> None:
    assert parse_from_target(text) == expected


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("https://github.com/sharkdp/fd", "not a URL"),
        ("github/sharkdp/fd/v1/.zip", "drop the selector"),
        ("github/sharkdp/fd", "needs a tag"),
    ],
)
def test_parse_from_target_rejects(text, message) -> None:
    with pytest.raises(ValueError, match=message):
        parse_from_target(text)
