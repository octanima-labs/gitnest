"""Install panel of the terminal UI: check a release target, URL, or local file, then act on the result.

The panel follows :class:`gitnest.tui.model.PanelState`: editing, checking, checked, running, then done
or failed. A check resolves without side effects (:func:`gitnest.resolve_install_url` or
:func:`gitnest.check_install_source`); the actions offered by :func:`gitnest.tui.model.offered_actions`
then run the same library calls as ``gitnest download``, ``gitnest install -D``, ``gitnest install --update -D``,
``gitnest install --untrusted --from``, and ``gitnest switch``, installing exactly the checked asset
(``expect_asset``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, cast

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Input,
    Label,
    ProgressBar,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
)

from .. import installers, syspkg, ui
from ..config import CONF
from ..config import require_digest as config_require_digest
from ..digests import Verification, parse_sha256
from ..metadata import make_repo_key
from ..remotes import (
    DIRECT,
    GITHUB,
    AssetResolution,
    DownloadInfo,
    Remote,
    format_target,
    parse_from_target,
    require_release_support,
    tag_dir_name,
)
from ..utils import (
    INSTALL_WINDOWS_INSTALLER,
    INSTALLER_HANDOFF_MESSAGE,
    DownloadInstallInfo,
    InstallInfo,
    InstallSource,
    SwitchInfo,
    UpdateInfo,
    check_install_options,
    check_install_source,
    confirm_system_package,
    confirm_windows_installer,
    install,
    install_from_url,
    resolution_names,
    resolve_install_url,
    switch,
)
from .dialogs import Toggle
from .model import (
    ACTION_LABELS,
    DOWNLOAD,
    INSTALL,
    SIDE_BY_SIDE,
    SWITCH,
    Offer,
    PanelState,
    checks_as_update,
    digest_line,
    display_path,
    error_text,
    offered_actions,
    panel_transition,
)

if TYPE_CHECKING:
    from .app import GitnestApp, ProgressState

log = logging.getLogger("gitnest.tui")

RELEASE_MODE = "release-mode"
FILE_MODE = "file-mode"
CONFIRM_INSTALL = "confirm_install"
CHECK_HINT = "Press Enter in a field (or Check) to see what gitnest would install. Nothing is downloaded yet."


@dataclass(frozen=True)
class _Handoff:
    """A system package or Windows installer waiting for the user: the file, its origin, and the command."""

    path: Path
    origin: str | None
    command: str
    untrusted: tuple[str, str, str, str] | None = None
    kind: str = "system_package"
    """``system_package`` or ``windows_installer`` (see :class:`gitnest.HandoffInfo`)."""
    sha256: str | None = None
    """The digest the file was verified against; the confirmation checks it again."""

    @property
    def installer(self) -> bool:
        return self.kind == INSTALL_WINDOWS_INSTALLER

    @property
    def instructions(self) -> str:
        """What the user does with ``command``, ending before the command itself."""
        if self.installer:
            return f"{INSTALLER_HANDOFF_MESSAGE}. Run this in PowerShell, then Confirm install:"
        return "gitnest does not install system packages. Run this in a shell, then Confirm install:"


class InstallScreen(Screen[None]):
    """The install panel: release target or local file mode, check, actions, progress, and results."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "close", "Close / cancel download")]
    CSS = """
    InstallScreen #panel {
        height: 1fr;
    }
    InstallScreen TabbedContent {
        height: auto;
    }
    InstallScreen TabPane {
        padding: 0 1;
        height: auto;
    }
    InstallScreen .row {
        height: 1;
        margin: 0 0 0 0;
    }
    InstallScreen #common {
        padding: 0 1;
    }
    InstallScreen .label {
        width: 11;
        padding: 0 1 0 0;
    }
    InstallScreen .kind {
        width: 6;
        padding: 0 1 0 1;
    }
    InstallScreen .asset-name {
        width: 13;
        padding: 0 1 0 2;
    }
    InstallScreen Input {
        width: 1fr;
    }
    InstallScreen #ext, InstallScreen #suffix {
        width: 12;
    }
    InstallScreen Checkbox {
        width: auto;
        margin: 0 2 0 0;
    }
    InstallScreen #summary {
        height: auto;
        max-height: 5;
        padding: 0 1;
    }
    InstallScreen #summary.error {
        color: $error;
    }
    InstallScreen #assets {
        height: 1fr;
        min-height: 3;
    }
    InstallScreen #status-row {
        height: 1;
        padding: 0 1;
        display: none;
    }
    InstallScreen #status-row.shown {
        display: block;
    }
    InstallScreen #status {
        width: 1fr;
    }
    InstallScreen #bar {
        width: 30;
    }
    InstallScreen #actions {
        height: 1;
        padding: 0 1;
    }
    InstallScreen #actions Button {
        margin: 0 1 0 0;
    }
    InstallScreen #panel-log {
        height: 6;
        border: round $primary-darken-2;
    }
    """

    def __init__(self, target: str = "") -> None:
        super().__init__()
        self.prefill = target
        self.state = PanelState.EDITING
        self.resolution: AssetResolution | None = None
        self.local: InstallSource | None = None
        self.picked: str | None = None
        self.offer = Offer()
        self.handoff: _Handoff | None = None
        self.repo_key: str | None = None
        self._checked_target: str | None = None
        self._checked_digest: dict[str, Any] = {}
        """``sha256`` and ``require_digest`` of the last check, which the actions use."""
        self._return_focus: Widget | None = None
        self._notice: str | None = None
        """An explanation that stays shown while the user edits, until the next check."""

    @property
    def gitnest(self) -> GitnestApp:
        """The running :class:`gitnest.tui.app.GitnestApp`."""
        return cast("GitnestApp", self.app)

    # --- layout -----------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical(id="panel"):
            with TabbedContent(id="mode", initial=RELEASE_MODE):
                with TabPane("Release target", id=RELEASE_MODE):
                    with Horizontal(classes="row"):
                        yield Label("Target", classes="label")
                        yield Input(
                            self.prefill,
                            placeholder="PROVIDER/OWNER/REPO[/TAG][/SELECTOR] or URL",
                            id="target",
                            compact=True,
                        )
                    with Horizontal(classes="row"):
                        yield Toggle("Pre-releases", id="pre", compact=True)
                        yield Label("Kind", classes="kind")
                        yield Input(placeholder=".tar.gz", id="ext", compact=True)
                        yield Label("Asset name", classes="asset-name")
                        yield Input(placeholder="musl ^debug", id="asset-name", compact=True)
                with TabPane("Local file", id=FILE_MODE):
                    with Horizontal(classes="row"):
                        yield Label("File", classes="label")
                        yield Input(placeholder="~/Downloads/tool-1.2.AppImage", id="path", compact=True)
                    with Horizontal(classes="row"):
                        yield Label("Release", classes="label")
                        yield Input(
                            placeholder="PROVIDER/OWNER/REPO/TAG (empty for files in APP_DIR)", id="from", compact=True
                        )
                    with Horizontal(classes="row"):
                        yield Label("Origin", classes="label")
                        yield Input(placeholder="where the file came from (optional)", id="origin", compact=True)
            with Horizontal(classes="row", id="common"):
                yield Toggle("pipx", id="pipx", compact=True)
                yield Input(placeholder="suffix", id="suffix", compact=True)
                yield Toggle("Keep source", id="keep", compact=True)
                yield Toggle("Ignore platform", id="ignore", compact=True)
            with Horizontal(classes="row", id="digest-row"):
                yield Label("SHA-256", classes="label")
                yield Input(placeholder="digest you trust (optional; the only one for local files)", id="sha256", compact=True)
                yield Toggle("Require digest", _require_digest_default(), id="require-digest", compact=True)
            yield Static(Text(CHECK_HINT), id="summary")
            table: DataTable[str | Text] = DataTable(id="assets", cursor_type="row")
            yield table
            with Horizontal(id="status-row"):
                yield Label("", id="status")
                yield ProgressBar(id="bar", show_eta=False)
                yield Button("Cancel (Esc)", id="cancel", compact=True, variant="warning")
            with Horizontal(id="actions"):
                yield Button("Check", id="check", compact=True, variant="primary")
                for action, label in ACTION_LABELS.items():
                    yield Button(label, id=f"do-{action}", compact=True)
                yield Button("Copy command", id="copy", compact=True)
                yield Button("Confirm install", id=f"do-{CONFIRM_INSTALL}", compact=True, variant="primary")
        log_pane = RichLog(id="panel-log", markup=False, wrap=True, max_lines=500)
        log_pane.border_title = "Messages"
        yield log_pane
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#assets", DataTable)
        table.add_column("Status", key="status")
        table.add_column("Asset", key="asset")
        table.add_column("Reason", key="reason")
        self._render_actions()
        self.query_one("#target", Input).focus()

    # --- editing ----------------------------------------------------------------------

    @on(Input.Changed)
    @on(Checkbox.Changed)
    @on(TabbedContent.TabActivated)
    def _edited(self) -> None:
        if self.state in {PanelState.CHECKING, PanelState.RUNNING}:
            return
        self.state = panel_transition(self.state, "edit")
        self._clear_result()

    def _clear_result(self, summary: str | None = None) -> None:
        self.resolution = None
        self.local = None
        self.picked = None
        self.offer = Offer()
        self.handoff = None
        self.query_one("#assets", DataTable).clear()
        self._summary(summary or self._notice or CHECK_HINT)
        self._render_actions()

    def _summary(self, text: str, *, error: bool = False) -> None:
        summary = self.query_one("#summary", Static)
        summary.update(Text(text))
        summary.set_class(error, "error")

    def _render_actions(self) -> None:
        idle = self.state not in {PanelState.CHECKING, PanelState.RUNNING}
        checked = self.state == PanelState.CHECKED
        for widget in self.query("Input, Checkbox, Tabs").results(Widget):
            widget.disabled = not idle
        self.query_one("#check", Button).disabled = not idle
        for action in (*ACTION_LABELS, CONFIRM_INSTALL):
            self.query_one(f"#do-{action}", Button).display = checked and action in self.offer.actions
        handoff = self.handoff is not None and self.state in {PanelState.DONE, PanelState.CHECKED}
        self.query_one("#copy", Button).display = handoff
        self.query_one(f"#do-{CONFIRM_INSTALL}", Button).display = handoff

    def _mode(self) -> str:
        return str(self.query_one(TabbedContent).active)

    def _value(self, selector: str) -> str:
        return self.query_one(selector, Input).value.strip()

    def _checked_box(self, selector: str) -> bool:
        return self.query_one(selector, Checkbox).value

    def _common(self) -> dict[str, Any]:
        return {
            "pipx": self._checked_box("#pipx"),
            "pipx_suffix": self._value("#suffix") or None,
            "keep_source": self._checked_box("#keep"),
            "ignore_platform": self._checked_box("#ignore"),
        }

    def _digest_options(self) -> dict[str, Any]:
        """Return ``sha256`` and ``require_digest`` from the fields.

        :raises ValueError: for a malformed SHA-256 value, explaining the format.
        """
        text = self._value("#sha256")
        return {"sha256": parse_sha256(text) if text else None, "require_digest": self._checked_box("#require-digest")}

    def _release_options(self) -> dict[str, Any]:
        return {
            "ext": self._value("#ext") or None,
            "filters": tuple(self._value("#asset-name").split()),
            "prerelease": self._checked_box("#pre"),
        }

    # --- checking ---------------------------------------------------------------------

    @on(Input.Submitted)
    def _submitted(self) -> None:
        self.action_check()

    def action_check(self) -> None:
        """Check the target or file without changing anything, and show what would be installed."""
        if self.state in {PanelState.CHECKING, PanelState.RUNNING}:
            self.gitnest.notify("Wait for the running step to finish.", severity="warning", markup=False)
            return
        if self._mode() == RELEASE_MODE:
            self._check_release()
        else:
            self._check_file()

    def _start(self, event: str, description: str, job: Any, done: Any, failed: Any) -> None:
        self._notice = None
        previous = self.state
        self._return_focus = self.focused
        self.state = panel_transition(self.state, event)
        self._render_actions()
        if not self.gitnest.run_operation(description, job, done, failed):
            self.state = previous
            self._render_actions()

    def _restore_focus(self) -> None:
        if self._return_focus is not None and self._return_focus.is_attached and not self._return_focus.disabled:
            self._return_focus.focus()

    def _check_release(self) -> None:
        text = self._value("#target")
        if not text:
            self._summary("Type a release target such as github/OWNER/REPO, or a URL.", error=True)
            return
        common = self._common()
        options = self._release_options()
        try:
            check_install_options(
                text, ext=options["ext"], filters=options["filters"], pipx=common["pipx"], pipx_suffix=common["pipx_suffix"]
            )
            target = Remote.parse_target(text)
            digest = self._digest_options()
        except ValueError as error:
            self._summary(error_text(error), error=True)
            return
        owner, repo = target.remote._repo_path()
        provider = target.remote.name or GITHUB
        if provider == DIRECT:
            self._switch_to_file_mode(text, target.tag)
            return
        repo_key = make_repo_key(provider, owner, repo)
        as_update = checks_as_update(self.gitnest.model.app(repo_key))
        self._clear_result("Checking…")
        self._start(
            "check",
            f"Checking {text}",
            lambda: resolve_install_url(
                text,
                ext=options["ext"],
                filters=options["filters"],
                update=as_update,
                prerelease=options["prerelease"],
                **digest,
            ),
            lambda resolution: self._checked(text, repo_key, resolution, digest),
            self._check_failed,
        )

    def _switch_to_file_mode(self, text: str, tag: str | None) -> None:
        release = text if tag is not None else f"{text.rstrip('/')}/TAG"
        # Kept in _notice because the field and tab changes below fire edit events that clear the summary.
        self._notice = (
            "Direct apps are downloaded manually and have no forge to check. Choose the downloaded file "
            f"(release {release}), then check it."
        )
        self.query_one("#from", Input).value = release
        self.query_one(TabbedContent).active = FILE_MODE
        self.query_one("#path", Input).focus()
        self._summary(self._notice)

    def _checked(self, text: str, repo_key: str, resolution: AssetResolution, digest: dict[str, Any]) -> None:
        self.state = panel_transition(self.state, "checked")
        self.resolution = resolution
        self.repo_key = repo_key
        self._checked_target = text
        self._checked_digest = digest
        self._render_resolution()
        self._restore_focus()

    def _check_failed(self, error: BaseException) -> None:
        self.state = panel_transition(self.state, "failed")
        self._clear_result()
        self._summary(error_text(error), error=True)
        self._restore_focus()

    def _asset(self) -> str | None:
        """The file the actions would download: the only candidate, or the picked one."""
        if self.resolution is None:
            return None
        names = resolution_names(self.resolution)
        if len(names) == 1:
            return names[0]
        return self.picked if self.picked in names else None

    def _render_resolution(self) -> None:
        resolution = self.resolution
        assert resolution is not None
        report = resolution.report()
        asset = self._asset()
        self.offer = offered_actions(report, self.gitnest.model.app(self.repo_key), asset)
        table = self.query_one("#assets", DataTable)
        table.clear()
        for item in report["assets"]:
            status = item["status"]
            if status == "candidate" and item["name"] == self.picked:
                status = "picked"
            name = Text(item["name"])
            if item.get("label"):
                name.append(f" [{item['label']}]", style="dim")
            table.add_row(status, name, Text(item["reason"] or ""), key=item["name"])
        if resolution.source_url is not None and resolution.asset is None:
            archive = resolution_names(resolution)[0]
            table.add_row("selected", Text(archive), Text("source archive"), key=archive)
        lines = [_release_line(report)]
        if asset is not None:
            lines.append(f"Selected {asset}{_decided_by(report)}")
        elif report["result"] == "ambiguous":
            lines.append(f"Several assets fit: {', '.join(report['candidates'])}. Pick one with Enter in the list.")
        else:
            lines.append("Nothing fits this machine. Narrow or widen the selection with Kind, Asset name, or a selector.")
        line = digest_line(report.get("digest")) if asset is not None else None
        if line is not None:
            lines.append(line)
        if self.offer.notice is not None and asset is not None:
            lines.append(self.offer.notice)
        self._summary("\n".join(lines))
        self._render_actions()

    @on(DataTable.RowSelected, "#assets")
    def _row_selected(self, event: DataTable.RowSelected) -> None:
        resolution = self.resolution
        if self.state != PanelState.CHECKED or resolution is None or resolution.selection is None:
            return
        name = str(event.row_key.value)
        if resolution.outcome != "ambiguous" or name not in resolution_names(resolution):
            return
        self.picked = name
        text, repo_key, digest = self._checked_target, self.repo_key, self._checked_digest
        assert text is not None and repo_key is not None
        asset = next(candidate for candidate in resolution.selection.candidates if candidate.name == name)
        remote = require_release_support(Remote.parse_target(text).remote, "Check")
        # The picked asset's digest may come from a checksum file: look it up before offering actions.
        self._start(
            "check",
            f"Checking the digest of {name}",
            lambda: remote.plan_digest(resolution, asset, **digest),
            lambda planned: self._checked(text, repo_key, planned, digest),
            self._check_failed,
        )

    def _check_file(self) -> None:
        path_text = self._value("#path")
        if not path_text:
            self._summary("Type the path of the file to install.", error=True)
            return
        common = self._common()
        release = self._value("#from")
        try:
            check_install_options(pipx=common["pipx"], pipx_suffix=common["pipx_suffix"])
            context = parse_from_target(release) if release else None
            digest = self._digest_options()
        except ValueError as error:
            self._summary(error_text(error), error=True)
            return
        path = Path(path_text).expanduser()
        self._clear_result("Checking…")
        self._start(
            "check",
            f"Checking {path.name}",
            lambda: check_install_source(
                path,
                untrusted=context is not None,
                provider=context[0] if context else None,
                owner=context[1] if context else None,
                repo=context[2] if context else None,
                tag=context[3] if context else None,
                pipx=common["pipx"],
                ignore_platform=common["ignore_platform"],
                **digest,
            ),
            lambda source: self._checked_file(source, context, digest),
            self._check_failed,
        )

    def _checked_file(
        self, source: InstallSource, context: tuple[str, str, str, str] | None, digest: dict[str, Any]
    ) -> None:
        self.state = panel_transition(self.state, "checked")
        self.local = source
        self.repo_key = source.repo_key
        self._checked_digest = digest
        verification = source.verification
        pinned = verification.sha256 if verification is not None and verification.verified else None
        table = self.query_one("#assets", DataTable)
        table.clear()
        table.add_row("selected", Text(source.path.name), Text(f"{source.kind} file"), key=source.path.name)
        lines = [f"{source.repo_key} {source.tag} → {display_path(source.destination)}"]
        if verification is not None:
            lines.append(f"Digest: {verification.label()}")
        if source.system_package:
            origin = self._value("#origin") or None
            try:
                command = _install_command(source, context, origin, pinned)
            except ValueError as error:  # no supported package manager on this machine
                self.state = panel_transition(self.state, "edit")
                self._clear_result()
                self._summary(f"gitnest does not install system packages, and {error}.", error=True)
                return
            self.handoff = _Handoff(source.path, origin, command, context, sha256=pinned)
            lines.append(self.handoff.instructions)
            lines.append(f"  {self.handoff.command}")
            self.offer = Offer()
        elif source.windows_installer:
            origin = self._value("#origin") or None
            release = format_target(*context) if context is not None else None
            command = installers.handoff_command(source.path, release, origin=origin, sha256=pinned)
            self.handoff = _Handoff(
                source.path, origin, command, context, kind=INSTALL_WINDOWS_INSTALLER, sha256=pinned
            )
            lines.append(self.handoff.instructions)
            lines.append(f"  {self.handoff.command}")
            self.offer = Offer()
        else:
            offer = offered_actions(
                {"release": source.tag, "result": "selected"}, self.gitnest.model.app(source.repo_key), source.path.name
            )
            self.offer = Offer(tuple(action for action in offer.actions if action != DOWNLOAD), offer.notice)
            if offer.notice:
                lines.append(offer.notice)
        self._summary("\n".join(lines))
        self._render_actions()
        self._restore_focus()

    # --- actions ----------------------------------------------------------------------

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        button = str(event.button.id)
        if button == "check":
            self.action_check()
        elif button == "cancel":
            self._cancel_download()
        elif button == "copy":
            self._copy()
        elif button.startswith("do-"):
            self.perform(button.removeprefix("do-"))

    def perform(self, action: str) -> None:
        """Run an offered action (``download``, ``install``, ``update``, ``side_by_side``, ``switch``,
        or ``confirm_install`` after a system package handoff)."""
        if action == CONFIRM_INSTALL and self.handoff is not None:
            self._confirm_install(self.handoff)
            return
        if self.state != PanelState.CHECKED or action not in self.offer.actions:
            self.gitnest.notify("Check again before acting: the inputs changed.", severity="warning", markup=False)
            return
        job = self._local_job(action) if self.local is not None else self._release_job(action)
        self._start("run", f"{ACTION_LABELS[action]} {self.repo_key}", job, self._done, self._failed)

    def _release_job(self, action: str) -> Any:
        text = self._checked_target
        resolution = self.resolution
        asset = self._asset()
        assert text is not None and resolution is not None and asset is not None
        digest = self._checked_digest
        if action == DOWNLOAD:
            return lambda: _download(text, resolution, asset, **digest)
        if action == SWITCH:
            tag = tag_dir_name(resolution.release.tag_name)
            repo_key = self.repo_key
            assert repo_key is not None
            return lambda: switch(repo_key, tag, choose_links=self.gitnest._choose_launchers)
        common = self._common()
        options = self._release_options()
        return lambda: install_from_url(
            text,
            ext=options["ext"],
            filters=options["filters"],
            prerelease=options["prerelease"],
            keep_source=common["keep_source"],
            pipx=common["pipx"],
            pipx_suffix=common["pipx_suffix"],
            ignore_platform=common["ignore_platform"],
            update=action != INSTALL,
            no_links=action == SIDE_BY_SIDE,
            choose_links=self.gitnest.choose_install_launchers,
            expect_asset=asset,
            **digest,
        )

    def _local_job(self, action: str) -> Any:
        source = self.local
        assert source is not None
        if action == SWITCH:
            return lambda: switch(source.repo_key, source.tag, choose_links=self.gitnest._choose_launchers)
        release = self._value("#from")
        context = parse_from_target(release) if release else None
        untrusted: dict[str, Any] = {}
        if context is not None:
            provider, owner, repo, tag = context
            untrusted = {"untrusted": True, "provider": provider, "owner": owner, "repo": repo}
            untrusted["new_tag" if action != INSTALL else "tag"] = tag
        common = self._common()
        origin = self._value("#origin") or None
        return lambda: install(
            source.path,
            update=action != INSTALL,
            no_links=action == SIDE_BY_SIDE,
            origin=origin,
            choose_links=self.gitnest.choose_install_launchers,
            **common,
            **untrusted,
            **self._checked_digest,
        )

    def _done(self, result: Any) -> None:
        self.state = panel_transition(self.state, "done")
        lines = _result_lines(result, self.repo_key or "")
        handoff = result.handoff if isinstance(result, DownloadInstallInfo) else None
        if handoff is not None:
            download = result.download
            verification = download.verification
            pinned = verification.sha256 if verification is not None and verification.verified else None
            self.handoff = _Handoff(download.path, download.source_url, handoff.command, kind=handoff.kind, sha256=pinned)
            lines = [f"Downloaded {download.filename}. {self.handoff.instructions}", f"  {handoff.command}"]
            line = _verification_line(download.filename, verification)
            if line is not None:
                lines.insert(1, line)
            if self.handoff.installer:
                log.warning("%s. Run in PowerShell:\n  %s", INSTALLER_HANDOFF_MESSAGE, handoff.command)
            else:
                log.warning("gitnest does not install system packages. Run:\n  %s", handoff.command)
        else:
            log.log(ui.SUCCESS, "%s", lines[0])
            for line in lines[1:]:
                log.info("%s", line)
        self._summary("\n".join(lines))
        if self.repo_key is not None:
            self.gitnest.prefer_app(self.repo_key)
        self._render_actions()
        self._restore_focus()

    def _failed(self, error: BaseException) -> None:
        if isinstance(error, ui.Cancelled):
            self.state = panel_transition(self.state, "cancelled")
            if self.resolution is not None:
                self._render_resolution()
            self._summary(f"{error}; nothing was saved. Run the action again when you are ready.")
        else:
            self.state = panel_transition(self.state, "failed")
            self._summary(error_text(error), error=True)
        self._render_actions()
        self._restore_focus()

    def _confirm_install(self, handoff: _Handoff) -> None:
        context = handoff.untrusted
        untrusted: dict[str, Any] = {}
        if context is not None:
            untrusted = dict(zip(("provider", "owner", "repo", "tag"), context, strict=True), untrusted=True)
        keep = self._checked_box("#keep")
        digest: dict[str, Any] = {"sha256": handoff.sha256, "require_digest": self._checked_digest.get("require_digest")}

        def confirm() -> InstallInfo:
            if handoff.installer:
                return confirm_windows_installer(handoff.path, keep_source=keep, origin=handoff.origin, **digest, **untrusted)
            return confirm_system_package(handoff.path, keep_source=keep, origin=handoff.origin, **digest, **untrusted)

        def confirmed(info: InstallInfo) -> None:
            self.handoff = None
            if info.kind == INSTALL_WINDOWS_INSTALLER:
                verified = "verified" if info.verified else "not verified"
                line = f"Confirmed Windows installer {info.source_path.name} ({verified})"
            else:
                line = f"Confirmed {info.package_manager} package {info.package_name} {info.package_version}"
            log.log(ui.SUCCESS, "%s into %s", line, info.destination)
            self._summary(f"{line}; gitnest recorded it.")
            if self.repo_key is not None:
                self.gitnest.prefer_app(self.repo_key)
            self._render_actions()

        def failed(error: BaseException) -> None:
            self._summary(error_text(error), error=True)
            self._render_actions()

        self.gitnest.run_operation(f"Confirming {handoff.path.name}", confirm, confirmed, failed)

    def _copy(self) -> None:
        if self.handoff is None:
            return
        self.app.copy_to_clipboard(self.handoff.command)
        self.gitnest.notify(
            "Copied the command. Some terminals ignore clipboard requests; select the text instead.", markup=False
        )

    # --- progress ---------------------------------------------------------------------

    def show_status(self, progress: ProgressState | None, activity: str | None) -> None:
        """Draw the download or extraction progress, or the running process."""
        row = self.query_one("#status-row")
        bar = self.query_one("#bar", ProgressBar)
        label = self.query_one("#status", Label)
        cancel = self.query_one("#cancel", Button)
        if progress is not None:
            label.update(Text(progress.text()))
            bar.display = True
            bar.update(total=progress.total, progress=progress.completed)
            cancel.display = progress.cancellable
        elif activity is not None:
            label.update(Text(f"⏳ {activity}…"))
            bar.display = False
            cancel.display = False
        row.set_class(progress is not None or activity is not None, "shown")

    def _cancel_download(self) -> None:
        progress = self.gitnest.progress
        if progress is not None and progress.cancellable:
            progress.cancel()
            self.gitnest.notify("Cancelling the download…", markup=False)

    def action_close(self) -> None:
        """Cancel a running download, or close the panel when nothing runs."""
        progress = self.gitnest.progress
        if self.state == PanelState.RUNNING and progress is not None and progress.cancellable:
            self._cancel_download()
            return
        if self.state in {PanelState.CHECKING, PanelState.RUNNING} or self.gitnest.busy is not None:
            self.gitnest.notify(f"Wait: {self.gitnest.busy or 'the step'} is still running.", severity="warning", markup=False)
            return
        self.dismiss(None)


def _require_digest_default() -> bool:
    """The Require digest toggle starts as ``REQUIRE_DIGEST``; an invalid setting starts it off."""
    try:
        return config_require_digest(CONF)
    except ValueError:
        return False


def _download(
    text: str, resolution: AssetResolution, asset: str, *, sha256: str | None = None, require_digest: bool | None = None
) -> DownloadInfo:
    """Download the checked file into ``APP_DIR`` as ``gitnest download`` does; record nothing."""
    remote = require_release_support(Remote.parse_target(text).remote, "Download")
    tag = resolution.release.tag_name
    digest: dict[str, Any] = {"sha256": sha256, "require_digest": require_digest}
    if resolution.asset is None and resolution.source_url is not None:
        return remote.download_asset(
            tag, resolution.inputs.ext, source_archive=True, release=resolution.release, **digest
        )
    return remote.download_asset(tag, filename=asset, release=resolution.release, **digest)


def _install_command(
    source: InstallSource, context: tuple[str, str, str, str] | None, origin: str | None, sha256: str | None = None
) -> str:
    """Return the install-and-confirm command of a local package, as ``gitnest install PACKAGE`` prints it."""
    manager = syspkg.manager_for(str(syspkg.package_kind(source.path)))
    release = format_target(*context) if context is not None else None
    return syspkg.install_handoff_command(manager, source.path, release, origin=origin, sha256=sha256)


def _verification_line(name: str, verification: Verification | None) -> str | None:
    """Return the result line of a file's verification, as the CLI reports it; ``None`` when unknown."""
    if verification is None or verification.sha256 is None:
        return None
    if verification.verified:
        source = verification.label().removeprefix("verified (").removesuffix(")")
        return f"Verified {name} ({source})"
    return f"{name} is unverified: no expected SHA-256 digest was available"


def _release_line(report: dict[str, Any]) -> str:
    parts = [f"Release {report['release']}"]
    if report.get("channel"):
        parts.append(str(report["channel"]))
    platform = report.get("platform")
    if platform:
        parts.append(" ".join(str(value) for value in (platform["os"], platform["arch"], platform["libc"]) if value))
    return " · ".join(parts)


def _decided_by(report: dict[str, Any]) -> str:
    reasons = []
    if report.get("preference"):
        reasons.append(f"preference {report['preference']}")
    if report.get("variant"):
        reasons.append(f"variant {report['variant']}")
    return f" (decided by {', '.join(reasons)})" if reasons else ""


def _install_lines(info: InstallInfo) -> list[str]:
    lines = []
    if info.link_paths:
        lines.append(f"Launchers: {', '.join(display_path(path) for path in info.link_paths)}")
    if info.shortcut_paths:
        lines.append(f"Shortcuts: {', '.join(display_path(path) for path in info.shortcut_paths)}")
    return [*lines, *info.notes]


def _switch_line(info: SwitchInfo) -> str:
    name = f"{info.provider}/{info.owner}/{info.repo}"
    was = f" (was {info.previous_tag})" if info.previous_tag else ""
    return f"{name} {info.tag} is now active{was}"


def _result_lines(result: Any, repo_key: str) -> list[str]:
    """Return the result of an action as the CLI reports it, first line first."""
    if isinstance(result, DownloadInfo):
        line = _verification_line(result.filename, result.verification)
        downloaded = f"Downloaded {result.filename} ({ui.format_size(result.size or 0)}) to {display_path(result.path)}"
        return [downloaded, *([line] if line else [])]
    if isinstance(result, SwitchInfo):
        return [_switch_line(result), *(f"Launcher {display_path(path)}" for path in result.link_paths), *result.notes]
    if isinstance(result, DownloadInstallInfo):
        result = result.update or result.install
    if isinstance(result, UpdateInfo):
        lines = [f"Updated {repo_key} to {result.new_tag} as {result.install.kind}"]
        if result.switch is not None:
            lines.append(_switch_line(result.switch))
        lines.extend(_install_lines(result.install))
        verified = _verification_line(result.install.source_path.name, result.install.verification)
        lines.extend([verified] if verified else [])
        lines.extend(f"Removed {repo_key} {removed.tag} (id {removed.install_id})" for removed in result.removed)
        lines.extend(result.notes)
        return lines
    if isinstance(result, InstallInfo):
        active = " and made it active" if result.link_paths else ""
        verified = _verification_line(result.source_path.name, result.verification)
        return [
            f"Installed {result.source_path.name} as {result.kind} into {display_path(result.destination)}{active}",
            *([verified] if verified else []),
            *_install_lines(result),
        ]
    return [str(result)]
