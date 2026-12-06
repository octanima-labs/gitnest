import io
import logging

import pytest
from rich.console import Console

from gitnest import ui

log = logging.getLogger("gitnest.test")


def _terminal(monkeypatch) -> None:
    monkeypatch.setattr(Console, "is_terminal", property(lambda _self: True))


def test_unconfigured_indicators_do_nothing(capsys) -> None:
    with ui.progress_bytes("file", 10) as advance:
        advance(5)
    with ui.spinner("working"):
        pass

    assert ui.indicators_enabled() is False
    assert capsys.readouterr() == ("", "")


def test_normal_verbosity_shows_info_and_success_on_stderr(capsys) -> None:
    ui.configure(ui.NORMAL)
    log.debug("hidden detail")
    log.info("Downloaded file")
    log.log(ui.SUCCESS, "Installed app")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Downloaded file" in captured.err
    assert "Installed app" in captured.err
    assert "hidden detail" not in captured.err


def test_quiet_shows_only_warnings(capsys) -> None:
    ui.configure(ui.QUIET)
    log.info("progress")
    log.log(ui.SUCCESS, "done")
    log.warning("Run this command")

    err = capsys.readouterr().err
    assert "progress" not in err
    assert "done" not in err
    assert "Run this command" in err


def test_verbose_shows_debug(capsys) -> None:
    ui.configure(ui.VERBOSE)
    log.debug("GET https://api.github.com/repos/o/r")

    assert "GET https://api.github.com/repos/o/r" in capsys.readouterr().err


def test_other_libraries_only_from_warning(capsys) -> None:
    ui.configure(ui.VERBOSE)
    logging.getLogger("urllib3.test").info("connection pool")

    assert "connection pool" not in capsys.readouterr().err


def test_messages_keep_brackets_and_do_not_wrap(capsys) -> None:
    ui.configure(ui.NORMAL)
    path = "/apps/github/o/r/v1[beta]/" + "a" * 300
    log.info("Installed into %s", path)

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert path in lines[0]
    assert lines[0] == lines[0].rstrip()


def test_indicators_need_a_terminal_and_normal_verbosity(monkeypatch) -> None:
    ui.configure(ui.NORMAL)
    assert ui.indicators_enabled() is False

    _terminal(monkeypatch)
    ui.configure(ui.NORMAL)
    assert ui.indicators_enabled() is True

    ui.configure(ui.QUIET)
    assert ui.indicators_enabled() is False


def test_progress_tracks_bytes_in_a_terminal(monkeypatch) -> None:
    _terminal(monkeypatch)
    ui.configure(ui.NORMAL)
    advances = []

    with ui.progress_bytes("file", 10) as advance:
        assert ui._State.active
        advance(4)
        advances.append(ui._State.active[-1].tasks[0].completed)
        with ui.progress_bytes("nested", 1) as nested:
            assert nested is ui._ignore

    assert advances == [4]
    assert not ui._State.active


def test_ask_returns_answer_or_default(monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("custom\n\n"))

    assert ui.ask("Launcher name", "app") == "custom"
    assert ui.ask("Launcher name", "app") == "app"


def test_ask_pauses_active_display(monkeypatch) -> None:
    _terminal(monkeypatch)
    ui.configure(ui.NORMAL)
    monkeypatch.setattr("sys.stdin", io.StringIO("yes\n"))
    events = []

    with ui.spinner("working"):
        display = ui._State.active[-1]
        stop, start = display.stop, display.start
        monkeypatch.setattr(display, "stop", lambda: (events.append("stop"), stop()))
        monkeypatch.setattr(display, "start", lambda: (events.append("start"), start()))
        assert ui.ask("Continue") == "yes"
        assert events == ["stop", "start"]


def test_choose_lists_options_on_stderr(monkeypatch, capsys) -> None:
    ui.configure(ui.QUIET)
    monkeypatch.setattr("sys.stdin", io.StringIO("2\n"))

    answer = ui.choose("Select one:", ["a [x]", "b"])

    captured = capsys.readouterr()
    assert answer == "2"
    assert captured.out == ""
    assert "Select one:" in captured.err
    assert "1. a [x]" in captured.err
    assert "2. b" in captured.err
    assert "Selection:" in captured.err


def test_out_writes_stdout(capsys) -> None:
    ui.out("data line")

    assert capsys.readouterr() == ("data line\n", "")


def test_unknown_verbosity_raises() -> None:
    with pytest.raises(ValueError, match="Unknown verbosity"):
        ui.configure(5)


@pytest.mark.parametrize(("answers", "expected"), [("y\n", True), ("YES\n", True), ("n\n", False), ("\n", False)])
def test_confirm_returns_the_answer(monkeypatch, answers, expected) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(answers))

    assert ui.confirm("Remove them?") is expected


def test_confirm_lists_details_and_asks_again_for_other_answers(monkeypatch, capsys) -> None:
    ui.configure(ui.QUIET)
    monkeypatch.setattr("sys.stdin", io.StringIO("maybe\ny\n"))

    assert ui.confirm("Remove them?", ["  v1.0.0", "  v2.0.0"]) is True

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "v1.0.0" in captured.err
    assert "v2.0.0" in captured.err
    assert "Remove them? [y/N]" in captured.err
    assert "Answer y or n." in captured.err


def test_confirm_on_closed_input_raises_eof(monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    with pytest.raises(EOFError):
        ui.confirm("Remove them?")


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_attach_handler_routes_records_to_the_handler_alone(capsys, monkeypatch) -> None:
    _terminal(monkeypatch)
    ui.configure(ui.NORMAL)
    handler = _Collect()

    ui.attach_handler(handler)
    log.debug("hidden detail")
    log.info("Downloaded file")
    log.log(ui.SUCCESS, "Installed app")
    logging.getLogger("urllib3").info("third-party detail")
    logging.getLogger("urllib3").warning("third-party warning")
    with ui.progress_bytes("file", 10) as advance:
        advance(5)
    with ui.spinner("working"):
        pass

    assert [record.getMessage() for record in handler.records] == [
        "Downloaded file",
        "Installed app",
        "third-party warning",
    ]
    assert ui.indicators_enabled() is False
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "question",
    [
        lambda: ui.ask("Name"),
        lambda: ui.choose("Pick one", ["a", "b"]),
        lambda: ui.confirm("Delete?", ["details"]),
    ],
)
def test_attached_handler_refuses_terminal_questions(capsys, monkeypatch, question) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("1\n"))
    ui.attach_handler(_Collect())

    with pytest.raises(RuntimeError, match="cannot ask on the terminal"):
        question()

    assert capsys.readouterr() == ("", "")


def test_configure_after_attach_allows_questions_again(monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("tool\n"))
    ui.attach_handler(_Collect())
    ui.configure(ui.NORMAL)

    assert ui.ask("Name") == "tool"
