"""Terminal output of the gitnest CLI.

Data goes to stdout through :func:`out`. Status messages, progress indicators, and questions go to
stderr through :data:`CONSOLE`, which the log handler and the progress displays share so that
records render above a live progress bar instead of breaking it.

Library modules log through ``logging.getLogger(__name__)`` and call :func:`progress_bytes`,
:func:`spinner`, :func:`choose`, and :func:`ask` freely: until :func:`configure` runs (the CLI calls
it once per command), indicators do nothing and questions use a plain console prompt. Library modules
avoid ``tuning.getLogger``: its ``isEnabledFor`` configures a stdout handler on first use, which
would put status text into command data.

A front end that owns the terminal (such as the terminal UI) installs a :class:`Reporter` with
:func:`use_reporter`: progress, spinners, and the output of processes gitnest starts then go to it
instead of stderr, and questions on the terminal raise instead of reading stdin.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import Any, ClassVar, Protocol

import tuning
from rich.console import Console
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.table import Column
from rich.text import Text

SUCCESS = 25
"""Level number of success messages; ``tuning`` renders it as ``SUCCESS``."""

QUIET = -1
NORMAL = 0
VERBOSE = 1

CLI_LOGGER = "gitnest.cli"
CONSOLE = Console(stderr=True)
"""The single stderr console shared by log records, progress displays, and questions."""

_NO_WRAP_WIDTH = 4000
_DESCRIPTION_WIDTH = 32
_LEVELS = {QUIET: logging.WARNING, NORMAL: logging.INFO, VERBOSE: logging.DEBUG}


class Cancelled(Exception):
    """Raised inside a cancellable progress (see :func:`progress_bytes`) once the front end cancels it."""


class ProgressHandle(Protocol):
    """One progress display of a :class:`Reporter`."""

    def advance(self, count: int) -> None:
        """Add ``count`` bytes (or units) of progress."""

    @property
    def cancelled(self) -> bool:
        """Whether the user asked to cancel; read only for cancellable progress."""


class Reporter(Protocol):
    """Receives gitnest's progress, spinners, and child process output instead of the terminal."""

    def progress(self, description: str, total: int | None, cancellable: bool) -> AbstractContextManager[ProgressHandle]:
        """Show a progress for the duration of the returned context; ``total`` may be unknown."""

    def spinner(self, description: str) -> AbstractContextManager[object]:
        """Show that ``description`` is running for the duration of the returned context."""

    def process_output(self, line: str) -> None:
        """Show one line of output of a process gitnest started (pip, pipx, an installer)."""


class _State:
    configured = False
    indicators = False
    attached = False
    reporter: Reporter | None = None
    active: ClassVar[list[Any]] = []


class _Handler(tuning.TunedHandler):
    """``TunedHandler`` that does not pad each record to the console width."""

    def render(self, **kwargs: Any) -> Any:
        output = super().render(**kwargs)
        output.expand = False
        return output


def configure(verbosity: int = NORMAL) -> None:
    """Send gitnest log records to :data:`CONSOLE` and enable progress indicators.

    ``verbosity`` is :data:`QUIET` (warnings and errors, no indicators), :data:`NORMAL`
    (information and success too), or :data:`VERBOSE` (debug detail too). Indicators appear only
    when stderr is a terminal. When it is not, lines are never wrapped, so redirected messages stay
    one record per line. Records of other libraries are shown from warning level up.
    """
    if verbosity not in _LEVELS:
        raise ValueError(f"Unknown verbosity: {verbosity}")
    terminal = CONSOLE.is_terminal
    if not terminal:
        CONSOLE.width = _NO_WRAP_WIDTH
    handler = _Handler(console=CONSOLE, markup=False, show_time=False, show_path=False)
    tuning.basicConfig(handlers=[handler], level=logging.WARNING, force=True)
    logging.getLogger("gitnest").setLevel(_LEVELS[verbosity])
    _State.configured = True
    _State.indicators = terminal and verbosity != QUIET
    _State.attached = False


def attach_handler(handler: logging.Handler) -> None:
    """Send gitnest log records to ``handler`` alone, for a program that owns the whole terminal.

    gitnest records from information level up reach ``handler``, and other libraries' records from
    warning level up. Progress indicators are off and nothing is written to stderr. Until
    :func:`configure` runs again, :func:`ask`, :func:`choose`, and :func:`confirm` raise
    ``RuntimeError`` instead of reading the terminal.
    """
    tuning.basicConfig(handlers=[handler], level=logging.WARNING, force=True)
    logging.getLogger("gitnest").setLevel(logging.INFO)
    _State.configured = False
    _State.indicators = False
    _State.attached = True


def _check_terminal_free(question: str) -> None:
    if _State.attached or _State.reporter is not None:
        raise RuntimeError(f"gitnest cannot ask on the terminal while another program owns it: {question}")


@contextmanager
def use_reporter(reporter: Reporter) -> Iterator[Reporter]:
    """Send progress, spinners, and process output to ``reporter`` while the block runs.

    The reporter is process-wide, so install it around work that runs one operation at a time.
    :func:`progress_bytes` and :func:`spinner` delegate to it whether or not :func:`configure` ran,
    processes gitnest starts get their output read line by line and passed to
    :meth:`Reporter.process_output` (with stdin closed), and :func:`ask`, :func:`choose`, and
    :func:`confirm` raise ``RuntimeError`` naming the question instead of reading stdin.
    """
    previous = _State.reporter
    _State.reporter = reporter
    try:
        yield reporter
    finally:
        _State.reporter = previous


def current_reporter() -> Reporter | None:
    """Return the reporter installed with :func:`use_reporter`, or ``None``."""
    return _State.reporter


def cli_logger() -> Any:
    """Return the logger for the CLI's own messages; it styles questions through ``prompt()``."""
    return tuning.getLogger(CLI_LOGGER)


def indicators_enabled() -> bool:
    """Return whether progress bars and spinners are shown."""
    return _State.indicators


@contextmanager
def _live(display: Any) -> Iterator[None]:
    _State.active.append(display)
    try:
        with display:
            yield
    finally:
        _State.active.remove(display)


@contextmanager
def progress_bytes(
    description: str, total: int | None, *, cancellable: bool = False
) -> Iterator[Callable[[int], None]]:
    """Show a byte progress bar while the block runs and yield its ``advance(count)`` callable.

    ``total`` may be ``None`` when the size is unknown. The bar disappears when the block ends.
    Without indicators (or inside another indicator, since Rich allows one live display at a time)
    the yielded callable does nothing. With a
    reporter installed (see :func:`use_reporter`) the reporter shows the progress; when
    ``cancellable`` and the reporter's handle reports a cancel request, ``advance()`` raises
    :class:`Cancelled`.
    """
    reporter = _State.reporter
    if reporter is not None:
        with reporter.progress(description, total, cancellable) as handle:

            def advance(count: int) -> None:
                handle.advance(count)
                if cancellable and handle.cancelled:
                    raise Cancelled(f"Cancelled {description}")

            yield advance
        return
    if not _State.indicators or _State.active:
        yield _ignore
        return
    progress = Progress(
        TextColumn(
            "{task.description}",
            markup=False,
            table_column=Column(max_width=_DESCRIPTION_WIDTH, no_wrap=True, overflow="ellipsis"),
        ),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=CONSOLE,
        transient=True,
    )
    task = progress.add_task(description, total=total)
    with _live(progress):
        yield lambda count: progress.advance(task, count)


@contextmanager
def spinner(description: str) -> Iterator[None]:
    """Show a spinner naming the operation while the block runs (through the reporter, if installed)."""
    reporter = _State.reporter
    if reporter is not None:
        with reporter.spinner(description):
            yield
        return
    if not _State.indicators or _State.active:
        yield
        return
    with _live(CONSOLE.status(Text(description))):
        yield


def _ignore(_count: int) -> None:
    return None


def ask(
    message: str,
    default: str | None = None,
    *,
    validate: Callable[[str], str | None] | None = None,
) -> str:
    """Ask ``message`` on stderr and return the stripped answer, or ``default`` for an empty one.

    ``validate`` returns why an answer is unusable, or ``None``; unusable answers are rejected
    with that reason and the question is asked again. Any active progress display pauses while
    waiting. Answers are read through ``input()``, so ``EOFError`` ends a closed input.
    """
    _check_terminal_free(message)
    prompt = f"{message} [{default}]:" if default is not None else f"{message}:"
    display = _State.active[-1] if _State.active else None
    if display is not None:
        display.stop()
    try:
        while True:
            answer = _read(prompt).strip()
            if not answer and default is not None:
                answer = default
            problem = validate(answer) if validate is not None else None
            if problem is None:
                return answer
            _reject(problem)
    finally:
        if display is not None:
            display.start()


def _read(prompt: str) -> str:
    if _State.configured:
        return str(cli_logger().prompt(prompt, markup=False))
    return CONSOLE.input(Text(f"{prompt} "))


def _reject(problem: str) -> None:
    if _State.configured:
        cli_logger().warning(problem)
    else:
        CONSOLE.print(Text(problem, style="yellow"))


def choose(title: str, options: Sequence[str], *, question: str = "Selection") -> str:
    """Show ``title`` and the numbered ``options`` on stderr and return the raw answer.

    The list is shown at every verbosity, since the user must see it to answer.
    """
    _check_terminal_free(title)
    CONSOLE.print(Text(title))
    for index, option in enumerate(options, start=1):
        CONSOLE.print(Text(f"{index}. {option}"))
    return ask(question)


_YES = {"y", "yes"}
_NO = {"", "n", "no"}


def confirm(message: str, details: Sequence[str] = ()) -> bool:
    """Show ``details`` (one line each) on stderr, ask ``message`` as a yes/no question, and return the answer.

    An empty answer means no. Other answers than yes or no are asked again. The details are shown at
    every verbosity, since the user must see them to answer.
    """
    _check_terminal_free(message)
    for line in details:
        CONSOLE.print(Text(line))

    def problem(answer: str) -> str | None:
        return None if answer.lower() in _YES | _NO else "Answer y or n."

    return ask(f"{message} [y/N]", validate=problem).lower() in _YES


def format_size(size: int) -> str:
    """Return ``size`` bytes as a short human-readable string, such as ``4.0 KiB``."""
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{size} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def out(text: str = "") -> None:
    """Write ``text`` and a newline to stdout, the stream that carries command data."""
    sys.stdout.write(f"{text}\n")
