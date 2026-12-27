"""The Textual application of the terminal UI: panes, key bindings, background operations, and results.

Each action is one library call with the same rules and results as the matching CLI command. It runs
in a thread worker so the UI stays responsive; only one runs at a time. gitnest's log records reach the
log pane through :class:`PaneHandler`, and library callbacks that need an answer (launcher names)
ask through :meth:`GitnestApp.ask`, which shows a dialog from the worker thread and waits for it.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, ClassVar, TypeVar

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Input, RichLog, Static, Tree

from .. import ui, utils
from ..utils import (
    CleanInfo,
    SwitchInfo,
    UninstallInfo,
    clean_downloads,
    installed_versions,
    plan_clean,
    switch,
    uninstall,
)
from .dialogs import (
    CONFIRM_REMOVAL,
    ConfirmDialog,
    HandoffDialog,
    HelpDialog,
    LaunchersDialog,
)
from .model import (
    ACTIVE,
    EMPTY_MESSAGE,
    STATE_LABELS,
    AppView,
    BrowseModel,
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

log = logging.getLogger("gitnest.tui")

Result = TypeVar("Result")

LEVEL_MARKS = {
    logging.DEBUG: ("[#]", "magenta"),
    logging.INFO: ("[*]", "cyan"),
    ui.SUCCESS: ("[+]", "green"),
    logging.WARNING: ("[-]", "yellow"),
    logging.ERROR: ("[!]", "bold red"),
    logging.CRITICAL: ("!!!", "bold red"),
}
"""Level prefixes of the log pane, the same symbols the CLI prints on stderr."""

MAIN_ACTIONS = frozenset(
    {"switch", "uninstall", "uninstall_app", "delete", "clean", "filter", "refresh", "help", "install"}
)
"""Actions of the main screen; dialogs on top of it disable them."""


def record_line(record: logging.LogRecord) -> Text:
    """Return ``record`` as one log pane entry: the level prefix and the plain message."""
    mark, style = LEVEL_MARKS.get(record.levelno, ("[*]", ""))
    line = Text(f"{mark} ", style=style)
    line.append(record.getMessage())
    return line


class PaneHandler(logging.Handler):
    """Forward log records to the app's log pane, from the UI thread or from worker threads."""

    def __init__(self, app: GitnestApp) -> None:
        super().__init__()
        self.app = app

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.app.write_log(record_line(record))
        except Exception:  # noqa: BLE001  a log record must never break the operation that emits it
            self.handleError(record)


class ProgressState:
    """One progress of the reporter, updated from a worker thread and drawn by the UI."""

    UPDATE_INTERVAL = 0.1

    def __init__(self, app: GitnestApp, description: str, total: int | None, cancellable: bool) -> None:
        self.app = app
        self.description = description
        self.total = total
        self.cancellable = cancellable
        self.completed = 0
        self.started = time.monotonic()
        self._drawn = 0.0
        self._cancel = threading.Event()

    def advance(self, count: int) -> None:
        self.completed += count
        now = time.monotonic()
        if now - self._drawn >= self.UPDATE_INTERVAL:
            self._drawn = now
            self.app.on_ui(self.app.show_progress, self)

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def cancel(self) -> None:
        """Ask the download to stop; its next chunk raises :class:`gitnest.ui.Cancelled`."""
        self._cancel.set()

    @property
    def speed(self) -> float:
        """Bytes per second so far."""
        elapsed = time.monotonic() - self.started
        return self.completed / elapsed if elapsed > 0 else 0.0

    def text(self) -> str:
        """``NAME  1.2 MiB / 5.0 MiB  800.0 KiB/s``."""
        size = ui.format_size(self.completed)
        if self.total:
            size = f"{size} / {ui.format_size(self.total)}"
        return f"{self.description}  {size}  {ui.format_size(int(self.speed))}/s"


class TuiReporter:
    """:class:`gitnest.ui.Reporter` of the terminal UI: progress, running processes, and their output."""

    def __init__(self, app: GitnestApp) -> None:
        self.app = app

    @contextmanager
    def progress(self, description: str, total: int | None, cancellable: bool) -> Iterator[ProgressState]:
        state = ProgressState(self.app, description, total, cancellable)
        self.app.on_ui(self.app.show_progress, state)
        try:
            yield state
        finally:
            self.app.on_ui(self.app.show_progress, None)

    @contextmanager
    def spinner(self, description: str) -> Iterator[None]:
        self.app.on_ui(self.app.show_activity, description)
        try:
            yield
        finally:
            self.app.on_ui(self.app.show_activity, None)

    def process_output(self, line: str) -> None:
        self.app.write_log(Text(f"    {line}", style="dim"))


class VersionTable(DataTable[str | Text]):
    """The versions of the selected app; Enter switches to the highlighted version."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("enter", "app.switch", "Switch", show=False)]


class FilterInput(Input):
    """The app filter; Escape clears it, Enter keeps it, and both return to the app tree."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "app.clear_filter", "Clear filter", show=False)]


class GitnestApp(App[None]):
    """Browse the apps in ``APP_DIR`` and switch, uninstall, delete, or clean them."""

    TITLE = "gitnest"
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    #main {
        height: 1fr;
    }
    #sidebar {
        width: 30;
        max-width: 40%;
    }
    #filter {
        border: none;
        height: 1;
        padding: 0 1;
    }
    #apps {
        height: 1fr;
        border: round $primary-darken-2;
    }
    #apps:focus-within, #versions:focus {
        border: round $accent;
    }
    #content {
        width: 1fr;
    }
    #banner {
        height: auto;
        max-height: 4;
        color: $warning;
        padding: 0 1;
        display: none;
    }
    #banner.shown {
        display: block;
    }
    #empty {
        padding: 1 1;
        display: none;
    }
    #empty.shown {
        display: block;
    }
    #versions {
        height: 1fr;
        border: round $primary-darken-2;
    }
    #details {
        height: auto;
        max-height: 6;
        padding: 0 1;
    }
    #log {
        height: 7;
        border: round $primary-darken-2;
    }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("s", "switch", "Switch"),
        Binding("u", "uninstall", "Uninstall"),
        Binding("U", "uninstall_app", "Uninstall app", show=False),
        Binding("x", "delete", "Delete"),
        Binding("c", "clean", "Clean"),
        Binding("i", "install", "Install"),
        Binding("slash", "filter", "Filter", key_display="/"),
        Binding("r", "refresh", "Refresh", show=False),
        Binding("question_mark", "help", "Help", key_display="?"),
        Binding("q", "quit", "Quit"),
    ]

    busy: reactive[str | None] = reactive(None)
    """Description of the running operation, or ``None`` when no operation runs."""

    def __init__(self) -> None:
        super().__init__()
        self.model = BrowseModel(app_dir=Path(), apps=())
        self.handler = PaneHandler(self)
        self._ui_thread: int | None = None
        self._pending: list[threading.Event] = []
        self._early: list[Text] = []
        self._closed = False
        self._scopes = ExitStack()
        self.progress: ProgressState | None = None
        """The download or extraction in progress, or ``None``."""
        self.activity: str | None = None
        """The process or request running now (pipx, pip, an API query), or ``None``."""
        self._app_key: str | None = None
        self._version_key: str | None = None

    # --- layout -----------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="main"):
            with Vertical(id="sidebar"):
                yield FilterInput(placeholder="/ to filter apps", id="filter")
                tree: Tree[str | None] = Tree("Apps", id="apps")
                tree.show_root = False
                tree.border_title = "Apps"
                yield tree
            with Vertical(id="content"):
                yield Static(id="banner")
                yield Static(id="empty")
                table = VersionTable(id="versions", cursor_type="row", zebra_stripes=False)
                table.border_title = "Versions"
                yield table
                yield Static(id="details")
        pane = RichLog(id="log", markup=False, wrap=True, max_lines=1000)
        pane.border_title = "Messages"
        yield pane
        yield Footer()

    def on_mount(self) -> None:
        self._ui_thread = threading.get_ident()
        # Progress, spinners, and process output of the library go to the UI while it runs.
        self._scopes.enter_context(ui.use_reporter(TuiReporter(self)))
        for line in self._early:
            self.write_log(line)
        self._early.clear()
        table = self.query_one(VersionTable)
        table.add_column("State", key="state")
        table.add_column("Tag", key="tag")
        table.add_column("Kind", key="kind")
        table.add_column("Channel", key="channel")
        table.add_column("Origin", key="origin")
        self.reload()
        self.query_one("#apps", Tree).focus()

    def on_unmount(self) -> None:
        self._closed = True
        self._scopes.close()
        # A worker waiting for a dialog answer must not keep the process alive after the UI ends.
        for answered in self._pending:
            answered.set()

    # --- model and rendering ----------------------------------------------------------

    def reload(self) -> None:
        """Read ``APP_DIR`` again and redraw, keeping the selected app and version when they remain."""
        try:
            self.model = load_model()
        except Exception as error:  # noqa: BLE001  shown in the UI, which stays open
            self.model = BrowseModel(app_dir=Path(), apps=())
            self._report_error(error)
        self._render_banner()
        self._render_tree()

    def _visible_apps(self) -> tuple[AppView, ...]:
        return filter_apps(self.model.apps, self.query_one(FilterInput).value)

    def _render_banner(self) -> None:
        banner = self.query_one("#banner", Static)
        banner.update(Text("\n".join(f"⚠ {note}" for note in self.model.notes)))
        banner.set_class(bool(self.model.notes), "shown")

    def _render_tree(self) -> None:
        tree: Tree[str | None] = self.query_one("#apps", Tree)
        apps = self._visible_apps()
        tree.clear()
        groups: dict[tuple[str, ...], Any] = {}
        for app in apps:
            provider = groups.get((app.provider,))
            if provider is None:
                provider = groups[(app.provider,)] = tree.root.add(Text(app.provider), expand=True)
            owner = groups.get((app.provider, app.owner))
            if owner is None:
                owner = groups[(app.provider, app.owner)] = provider.add(Text(app.owner), expand=True)
            label = Text(app.repo)
            if app.active is not None:
                label.append(" ●")
            owner.add_leaf(label, data=app.repo_key)
        if apps:
            if all(app.repo_key != self._app_key for app in apps):
                self._app_key = apps[0].repo_key
            node = next(node for node in _leaves(tree.root) if node.data == self._app_key)
            # Node lines exist only after the tree lays out its new nodes.
            tree.call_after_refresh(tree.move_cursor, node)
        else:
            self._app_key = None
        empty = self.query_one("#empty", Static)
        if not self.model.apps:
            empty.update(Text(EMPTY_MESSAGE))
        elif not apps:
            empty.update(Text(f"No apps match {self.query_one(FilterInput).value.strip()!r}. Press Escape in the filter to clear it."))
        empty.set_class(not apps, "shown")
        self.query_one(VersionTable).display = bool(apps)
        self.query_one("#details", Static).display = bool(apps)
        self._render_versions()

    def _render_versions(self) -> None:
        table = self.query_one(VersionTable)
        app = self.selected_app()
        table.clear()
        table.border_title = app.repo_key if app is not None else "Versions"
        if app is None:
            self._version_key = None
            self._render_details()
            return
        row = 0
        for index, version in enumerate(app.versions):
            key = _version_key(version)
            table.add_row(
                STATE_LABELS[version.state],
                Text(version.tag),
                Text(version.kind),
                Text(version.channel or ""),
                Text(origin_label(version.origin)),
                key=key,
            )
            if key == self._version_key:
                row = index
        if app.versions:
            table.move_cursor(row=row)
            self._version_key = _version_key(app.versions[row])
        else:
            self._version_key = None
        self._render_details()

    def _render_details(self) -> None:
        details = self.query_one("#details", Static)
        version = self.selected_version()
        if version is None:
            details.update("")
            return
        if version.state == "downloaded":
            lines = [f"Downloaded only: {display_path(version.path) if version.path else ''}", "x deletes it."]
        else:
            facts = [STATE_LABELS[version.state], version.kind]
            if version.channel:
                facts.append(version.channel)
            if version.installed_at:
                facts.append(f"installed {version.installed_at[:16].replace('T', ' ')}")
            lines = ["  ".join(facts)]
            launchers = ", ".join(display_path(path) for path in version.launchers)
            lines.append(f"Launchers: {launchers or 'none'}")
            if version.package_name:
                lines.append(f"Package: {version.package_name}")
            if version.verification is not None:
                digest = f"  SHA-256 {version.verification.sha256}" if version.verification.sha256 else ""
                lines.append(f"Verification: {version.verification.label()}{digest}")
            if version.origin:
                lines.append(f"Origin: {version.origin}")
            if version.path is not None:
                lines.append(f"Path: {display_path(version.path)}")
            lines.append(f"ID: {version.install_id}")
        details.update(Text("\n".join(lines)))

    def selected_app(self) -> AppView | None:
        """Return the app highlighted in the app tree, or ``None``."""
        return self.model.app(self._app_key)

    def selected_version(self) -> VersionView | None:
        """Return the version highlighted in the version table, or ``None``."""
        app = self.selected_app()
        if app is None:
            return None
        return next((version for version in app.versions if _version_key(version) == self._version_key), None)

    @on(Tree.NodeHighlighted, "#apps")
    def _app_highlighted(self, event: Tree.NodeHighlighted[str | None]) -> None:
        key = event.node.data
        if key is not None and key != self._app_key:
            self._app_key = key
            self._version_key = None
            self._render_versions()

    @on(Tree.NodeSelected, "#apps")
    def _app_selected(self, event: Tree.NodeSelected[str | None]) -> None:
        if event.node.data is not None:
            self.query_one(VersionTable).focus()

    @on(DataTable.RowHighlighted, "#versions")
    def _version_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._version_key = event.row_key.value
        self._render_details()

    @on(Input.Changed, "#filter")
    def _filter_changed(self) -> None:
        self._render_tree()

    @on(Input.Submitted, "#filter")
    def _filter_submitted(self) -> None:
        self.query_one("#apps", Tree).focus()

    # --- log pane and errors ----------------------------------------------------------

    def write_log(self, line: Text) -> None:
        """Append ``line`` to the log pane; safe to call from worker threads.

        Lines written before the pane exists appear once it does; lines after the UI ends are dropped.
        """
        if self._closed:
            return
        if self._ui_thread is None:
            self._early.append(line)
        elif threading.get_ident() == self._ui_thread:
            self.query_one("#log", RichLog).write(line)
            for screen in self.screen_stack[1:]:  # the install panel keeps its own copy
                for pane in screen.query("#panel-log").results(RichLog):
                    pane.write(line)
        elif self.is_running:
            self.call_from_thread(self.write_log, line)

    def on_ui(self, callback: Callable[..., Any], *args: Any) -> None:
        """Run ``callback`` on the UI thread: now when already there, else through ``call_from_thread``."""
        if self._closed or self._ui_thread is None:
            return
        if threading.get_ident() == self._ui_thread:
            callback(*args)
        elif self.is_running:
            self.call_from_thread(callback, *args)

    def show_progress(self, state: ProgressState | None) -> None:
        """Draw the reporter's progress, or remove it with ``None``."""
        self.progress = state
        self._render_status()

    def show_activity(self, description: str | None) -> None:
        """Show the process or request that runs now, or remove it with ``None``."""
        self.activity = description
        self._render_status()

    def _render_status(self) -> None:
        busy = self.busy
        status: str | None
        if self.progress is not None:
            status = self.progress.text()
        elif self.activity is not None:
            status = self.activity
        else:
            status = busy
        pane = self.query_one("#log", RichLog)
        pane.border_subtitle = f"⏳ {status}…" if busy and status else ""
        for screen in self.screen_stack[1:]:
            updater = getattr(screen, "show_status", None)
            if updater is not None:
                updater(self.progress, self.activity)

    def _report_error(self, error: BaseException) -> None:
        text = error_text(error)
        log.error("%s", text)
        log.debug("Traceback of the error above", exc_info=error)
        self.notify(text, title="Failed", severity="error", timeout=10, markup=False)

    def _refuse(self, reason: str) -> None:
        self.notify(reason, severity="warning", markup=False)

    def watch_busy(self, busy: str | None) -> None:
        self._render_status()

    # --- background operations --------------------------------------------------------

    def run_operation(
        self,
        description: str,
        job: Callable[[], Result],
        done: Callable[[Result], None],
        failed: Callable[[BaseException], None] | None = None,
    ) -> bool:
        """Run ``job`` in a worker thread and pass its result to ``done`` on the UI thread.

        Only one operation runs at a time: while one runs, others are refused with a notification
        and ``False`` is returned. A failure shows its message and notes, then calls ``failed``; a
        cancelled download is reported as information and also calls ``failed``. Either way the model
        is reloaded afterwards.
        """
        if self.busy is not None:
            self._refuse(f"Wait: {self.busy} is still running.")
            return False
        self.busy = description
        self._operate(job, done, failed)
        return True

    @work(thread=True, exclusive=True, group="gitnest")
    def _operate(
        self,
        job: Callable[[], Result],
        done: Callable[[Result], None],
        failed: Callable[[BaseException], None] | None,
    ) -> None:
        try:
            result = job()
        except ui.Cancelled as error:
            self._from_worker(self._report_cancelled, error)
            if failed is not None:
                self._from_worker(failed, error)
        except Exception as error:  # noqa: BLE001  the worker boundary: failures are shown, the UI stays open
            self._from_worker(self._report_error, error)
            if failed is not None:
                self._from_worker(failed, error)
        else:
            self._from_worker(done, result)
        finally:
            self._from_worker(self._finished)

    def _report_cancelled(self, error: ui.Cancelled) -> None:
        log.info("%s; nothing was saved.", error)
        self.notify(f"{error}; nothing was saved.", markup=False)

    def _from_worker(self, callback: Callable[..., Any], *args: Any) -> None:
        if self.is_running:
            self.call_from_thread(callback, *args)

    def _finished(self) -> None:
        self.busy = None
        self.reload()

    def ask(self, screen: ModalScreen[Result]) -> Result | None:
        """Show ``screen`` from a worker thread and return its answer once the user dismisses it.

        Returns ``None`` when the UI ends before an answer.
        """
        answered = threading.Event()
        answers: list[Result | None] = []

        def keep(answer: Result | None) -> None:
            answers.append(answer)
            answered.set()

        self._pending.append(answered)
        try:
            self._from_worker(self.push_screen, screen, keep)
            answered.wait()
        finally:
            self._pending.remove(answered)
        return answers[0] if answers else None

    def _choose_launchers(self, destination: Path, candidates: Sequence[Path], repo: str) -> tuple[tuple[str, Path], ...]:
        """``choose_links`` callback of :func:`gitnest.switch`: ask in a dialog; Escape chooses none.

        Choosing none makes :func:`gitnest.switch` raise "No launchers were chosen; … stays inactive.",
        which the UI shows as the switch's error, with nothing changed.
        """
        app = self.selected_app()
        label = app.repo_key if app is not None else repo
        shortcuts = utils._LINK_SHORTCUTS.get()
        return self.ask(LaunchersDialog(label, destination, candidates, repo, shortcuts=shortcuts)) or ()

    def choose_install_launchers(
        self, destination: Path, candidates: Sequence[Path], repo: str
    ) -> tuple[tuple[str, Path], ...]:
        """``choose_links`` callback of installs: ask in a dialog; none (or Escape) installs without launchers."""
        shortcuts = utils._LINK_SHORTCUTS.get()
        return self.ask(LaunchersDialog(repo, destination, candidates, repo, install=True, shortcuts=shortcuts)) or ()

    def prefer_app(self, repo_key: str) -> None:
        """Select ``repo_key`` in the app tree at the next reload (the app an install just changed)."""
        self._app_key = repo_key
        self._version_key = None

    # --- actions ----------------------------------------------------------------------

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # A dialog on top owns the keyboard: main-screen actions wait until it closes.
        return not (action in MAIN_ACTIONS and len(self.screen_stack) > 1)

    def _selection(self) -> tuple[AppView, VersionView] | None:
        app = self.selected_app()
        if app is None:
            self._refuse("Select an app first.")
            return None
        version = self.selected_version()
        if version is None:
            self._refuse(f"Select a version of {app.repo_key} first.")
            return None
        return app, version

    def _idle(self) -> bool:
        if self.busy is not None:
            self._refuse(f"Wait: {self.busy} is still running.")
            return False
        return True

    def action_switch(self) -> None:
        """Make the selected version the active one, as ``gitnest switch`` does."""
        selection = self._idle() and self._selection()
        if not selection:
            return
        app, version = selection
        problem = switch_problem(app, version)
        if problem is not None:
            self._refuse(problem)
            return
        self.run_operation(
            f"Switching {app.repo_key} to {version.tag}",
            lambda: switch(app.repo_key, version.tag, install_id=version.install_id, choose_links=self._choose_launchers),
            self._switched,
        )

    def _switched(self, info: SwitchInfo) -> None:
        name = f"{info.provider}/{info.owner}/{info.repo}"
        if info.previous_tag is not None:
            log.log(ui.SUCCESS, "%s %s is now active (was %s)", name, info.tag, info.previous_tag)
        else:
            log.log(ui.SUCCESS, "%s %s is now active", name, info.tag)
        for link in info.link_paths:
            log.info("Launcher %s", link)
        _log_notes(info.notes)

    def action_uninstall(self) -> None:
        """Uninstall the selected version after confirmation, as ``gitnest uninstall NAME --id ID`` does."""
        selection = self._idle() and self._selection()
        if not selection:
            return
        app, version = selection
        problem = uninstall_problem(app, version)
        if problem is not None:
            self._refuse(problem)
            return
        install_id = version.install_id

        def remove() -> UninstallInfo:
            return uninstall(app.repo_key, install_id=install_id)

        description = f"Uninstalling {app.repo_key} {version.tag}"
        if version.system_package:
            # Nothing changes yet: the library returns the command that removes the package.
            self.run_operation(f"Preparing removal of {app.repo_key} {version.tag}", remove, self._uninstalled)
            return
        lines = [_version_line(app, version)]
        if version.path is not None:
            lines.append(f"Removes {display_path(version.path)} and the launchers it owns.")
        if version.state == ACTIVE:
            lines.append("It is the active version: the newest other installed version that can switch becomes active.")

        def answered(confirmed: bool | None) -> None:
            if confirmed:
                self.run_operation(description, remove, self._uninstalled)

        self.push_screen(ConfirmDialog(f"Uninstall {app.repo_key} {version.tag}?", lines, confirm_label="Uninstall"), answered)

    def action_uninstall_app(self) -> None:
        """Uninstall every installed version of the selected app after confirmation, as ``gitnest uninstall NAME -y``."""
        app = self.selected_app() if self._idle() else None
        if app is None:
            if self.busy is None:
                self._refuse("Select an app first.")
            return
        problem = uninstall_app_problem(app)
        if problem is not None:
            self._refuse(problem)
            return
        try:
            records = installed_versions(app.repo_key)
        except Exception as error:  # noqa: BLE001  shown in the UI, which stays open
            self._report_error(error)
            return
        lines = []
        for record in reversed(records):
            version = next((item for item in app.versions if item.install_id == record.id), None)
            state = f"  {version.state}" if version is not None and version.state != "installed" else ""
            lines.append(f"{record.repo_key} {record.tag} (id {record.id}){state}")
        lines.append("Removes their directories and launchers. System packages get a removal command instead.")

        def answered(confirmed: bool | None) -> None:
            if confirmed:
                self.run_operation(
                    f"Uninstalling {app.repo_key}",
                    lambda: uninstall(app.repo_key, yes=True),
                    self._uninstalled,
                )

        question = f"Uninstall {app.repo_key} ({len(records)} version{'s' if len(records) != 1 else ''})?"
        self.push_screen(ConfirmDialog(question, lines, confirm_label="Uninstall"), answered)

    def _uninstalled(self, info: UninstallInfo) -> None:
        name = f"{info.provider}/{info.owner}/{info.repo}"
        for removed in info.removed:
            if removed.handoff is not None:
                log.warning("gitnest does not remove system packages. Run:\n  %s", removed.handoff.command)
                self._show_handoff(name, removed.tag, removed.install_id, removed.handoff.command)
                continue
            log.log(ui.SUCCESS, "Uninstalled %s %s (id %s)", name, removed.tag, removed.install_id)
            _log_notes(removed.notes)
        if info.promoted is not None:
            log.log(ui.SUCCESS, "%s %s is now active", name, info.promoted.tag)
            for link in info.promoted.link_paths:
                log.info("Launcher %s", link)
            _log_notes(info.promoted.notes)
        _log_notes(info.notes)

    def _show_handoff(self, name: str, tag: str, install_id: str, command: str) -> None:
        def answered(answer: str | None) -> None:
            if answer == CONFIRM_REMOVAL:
                self.run_operation(
                    f"Checking that {name} {tag} is removed",
                    lambda: uninstall(name, install_id=install_id, confirm=True),
                    self._uninstalled,
                )

        self.push_screen(HandoffDialog(f"{name} {tag}", command), answered)

    def action_delete(self) -> None:
        """Delete the selected downloaded-only version after confirmation, as ``gitnest clean NAME --tag TAG -y``."""
        selection = self._idle() and self._selection()
        if not selection:
            return
        app, version = selection
        problem = delete_problem(app, version)
        if problem is not None:
            self._refuse(problem)
            return
        self._plan_clean(app, version.tag)

    def action_clean(self) -> None:
        """Delete the selected app's unused downloads after confirmation, as ``gitnest clean NAME -y``."""
        app = self.selected_app() if self._idle() else None
        if app is None:
            if self.busy is None:
                self._refuse("Select an app first.")
            return
        problem = clean_problem(app)
        if problem is not None:
            self._refuse(problem)
            return
        self._plan_clean(app, None)

    def _plan_clean(self, app: AppView, tag: str | None) -> None:
        scope = f"{app.repo_key} {tag}" if tag is not None else app.repo_key

        def planned(plan: CleanInfo) -> None:
            if not plan.paths:
                self.notify(f"Nothing to clean for {scope}.", markup=False)
                return
            total = sum(item.size for item in plan.paths)
            lines = [f"{ui.format_size(item.size):>10}  {display_path(item.path)}" for item in plan.paths]
            lines.append(f"{ui.format_size(total):>10}  total, {len(plan.paths)} path(s)")

            def answered(confirmed: bool | None) -> None:
                if confirmed:
                    self.run_operation(
                        f"Deleting unused downloads of {scope}",
                        lambda: clean_downloads(app.repo_key, tag=tag, yes=True),
                        self._cleaned,
                    )

            self.push_screen(ConfirmDialog(f"Delete these unused downloads of {scope}?", lines, confirm_label="Delete"), answered)

        self.run_operation(f"Measuring unused downloads of {scope}", lambda: plan_clean(app.repo_key, tag=tag), planned)

    def _cleaned(self, info: CleanInfo) -> None:
        for item in info.paths:
            log.info("Deleted %s (%s)", item.path, ui.format_size(item.size))
        if info.paths:
            log.log(ui.SUCCESS, "Freed %s in %d path(s)", ui.format_size(info.freed), len(info.paths))
        _log_notes(info.notes)

    def action_install(self) -> None:
        """Open the install panel, prefilled with the selected app."""
        from .install import InstallScreen

        app = self.selected_app()
        self.push_screen(InstallScreen(app.repo_key if app is not None else ""))

    def action_filter(self) -> None:
        """Move the focus to the app filter."""
        self.query_one(FilterInput).focus()

    def action_clear_filter(self) -> None:
        """Clear the app filter and return to the app tree."""
        self.query_one(FilterInput).value = ""
        self.query_one("#apps", Tree).focus()

    def action_refresh(self) -> None:
        """Read ``APP_DIR`` again."""
        if self._idle():
            self.reload()
            self.notify("Refreshed from APP_DIR.", timeout=2)

    def action_help(self) -> None:
        """Show every key and its action."""
        self.push_screen(HelpDialog())

    async def action_quit(self) -> None:
        """Quit, unless an operation is still running."""
        if self._idle():
            self.exit()


def _leaves(node: Any) -> list[Any]:
    found = []
    for child in node.children:
        if child.data is not None:
            found.append(child)
        found.extend(_leaves(child))
    return found


def _version_key(version: VersionView) -> str:
    return version.install_id if version.install_id is not None else f"download:{version.tag}"


def _version_line(app: AppView, version: VersionView) -> str:
    state = f"  {version.state}" if version.state != "installed" else ""
    return f"{app.repo_key} {version.tag} (id {version.install_id}){state}"


def _log_notes(notes: Sequence[str]) -> None:
    for note in notes:
        log.info("%s", note)
