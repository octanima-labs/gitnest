"""Modal dialogs of the terminal UI: confirmations, launcher names, system package handoffs, and help.

Every dialog is answered with the keyboard; Escape cancels it and dismisses it with ``None`` (or
``False`` for confirmations).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar, TypeVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, Static

from ..utils import _bin_dir, _launcher_name_problem, _launcher_names

KEYS: tuple[tuple[str, str], ...] = (
    ("↑ ↓", "Move in the app tree or the version table"),
    ("Tab", "Move between the app tree, the version table, and the filter"),
    ("Enter / s", "Switch to the selected version"),
    ("u", "Uninstall the selected version"),
    ("U", "Uninstall the app (every installed version)"),
    ("x", "Delete the selected downloaded-only version"),
    ("c", "Clean the app's unused downloads"),
    ("i", "Open the install panel (prefilled with the selected app)"),
    ("/", "Filter apps by PROVIDER/OWNER/REPO (Escape clears)"),
    ("r", "Refresh from APP_DIR"),
    ("?", "Show this help"),
    ("q", "Quit"),
)
"""Every key of the main screen and its action, as the help dialog lists them."""

Answer = TypeVar("Answer")


class Toggle(Checkbox):
    """A checkbox that shows ``X`` only when checked, so its state never depends on color alone."""

    @property
    def BUTTON_INNER(self) -> str:  # type: ignore[override]
        return "X" if self.value else " "

DIALOG_CSS = """
Dialog {
    align: center middle;
}
Dialog > Vertical {
    width: 76;
    max-width: 100%;
    height: auto;
    max-height: 100%;
    border: thick $primary;
    background: $surface;
    padding: 0 1;
}
Dialog .title {
    text-style: bold;
    width: 100%;
}
Dialog VerticalScroll {
    height: auto;
    max-height: 12;
}
Dialog .buttons {
    height: auto;
    align-horizontal: right;
}
Dialog Button {
    margin: 0 0 0 1;
}
Dialog .problem {
    color: $error;
    height: auto;
}
Dialog .command {
    border: round $secondary;
    height: auto;
}
LaunchersDialog .candidate {
    height: auto;
}
LaunchersDialog Checkbox {
    width: 1fr;
}
LaunchersDialog Input {
    width: 24;
}
"""


class Dialog(ModalScreen[Answer]):
    """Base of the dialogs: a centered, bordered box over the main screen."""

    DEFAULT_CSS = DIALOG_CSS
    SCOPED_CSS = False  # the rules name the dialog classes themselves


class ConfirmDialog(Dialog[bool]):
    """Ask whether to run a destructive action, showing ``lines`` that list what it changes.

    ``y`` or the confirm button answers ``True``; ``n``, Escape, or Cancel answers ``False``.
    Cancel has the focus, so Enter alone never confirms.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", "answer(True)", "Yes"),
        Binding("n", "answer(False)", "No"),
        Binding("escape", "answer(False)", "Cancel"),
    ]

    def __init__(self, question: str, lines: Sequence[str], *, confirm_label: str = "Yes") -> None:
        super().__init__()
        self.question = question
        self.lines = tuple(lines)
        self.confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(Text(self.question), classes="title")
            with VerticalScroll():
                yield Static(Text("\n".join(self.lines)), id="lines")
            with Horizontal(classes="buttons"):
                yield Button("Cancel (n)", id="no")
                yield Button(f"{self.confirm_label} (y)", id="yes", variant="error")

    def on_mount(self) -> None:
        self.query_one("#no", Button).focus()

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, answer: bool) -> None:
        self.dismiss(answer)


class LaunchersDialog(Dialog[tuple[tuple[str, Path], ...] | None]):
    """Ask which executables of a version get launchers, and their names, as installs do.

    Names are proposed from the app name like the CLI proposes them and are checked with the same
    rules: a valid file name, not chosen twice, and not taken in the launcher directory (or the
    shortcut location, unless ``shortcuts`` is false, as for bare executables). Enter or the Switch
    button answers ``(name, executable)`` pairs; Escape answers ``None``.
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]

    def __init__(
        self,
        label: str,
        destination: Path,
        candidates: Sequence[Path],
        repo: str,
        *,
        install: bool = False,
        shortcuts: bool = True,
    ) -> None:
        super().__init__()
        self.shortcuts = shortcuts
        """Whether the launchers come with user-menu shortcuts (bare executables get none)."""
        self.label = label
        self.destination = destination
        self.candidates = tuple(candidates)
        self.repo = repo
        self.install = install
        """For a new install: choosing none (or Escape) installs without launchers."""
        self._proposals: dict[int, str] = {}
        self._edited: set[int] = set()

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(Text(f"Launchers for {self.label}"), classes="title")
            where = f"{_bin_dir()} and user-menu shortcuts" if self.shortcuts else f"{_bin_dir()}"
            if self.candidates and self.install:
                intro = (
                    f"Choose the executables that get launchers in {where}, "
                    "and their names. Choose none to install without launchers."
                )
            elif self.candidates:
                intro = (
                    f"No version is active. Choose the executables that get launchers in {where}, "
                    "and their names."
                )
            else:
                intro = f"No executables were found in {self.destination}. Press Escape to cancel."
            yield Static(Text(intro))
            with VerticalScroll():
                for index, candidate in enumerate(self.candidates):
                    with Horizontal(classes="candidate"):
                        yield Toggle(
                            Text(self._relative(candidate)),
                            value=len(self.candidates) == 1,
                            id=f"use-{index}",
                        )
                        yield Input(id=f"name-{index}", placeholder="launcher name")
            yield Static("", classes="problem", id="problem")
            with Horizontal(classes="buttons"):
                yield Button("No launchers (Esc)" if self.install else "Cancel (Esc)", id="cancel")
                yield Button("Install" if self.install else "Switch", id="ok", variant="primary", disabled=not self.candidates)

    def _relative(self, candidate: Path) -> str:
        try:
            return str(candidate.relative_to(self.destination))
        except ValueError:
            return str(candidate)

    def on_mount(self) -> None:
        self._propose()
        if self.candidates:
            self.query_one("#use-0", Checkbox).focus()

    def _selected(self) -> list[int]:
        return [index for index in range(len(self.candidates)) if self.query_one(f"#use-{index}", Checkbox).value]

    def _propose(self) -> None:
        """Fill the name of each selected executable the user has not edited with its proposal."""
        selected = self._selected()
        proposals = _launcher_names(self.repo, [self.candidates[index] for index in selected]) if selected else ()
        for index in range(len(self.candidates)):
            field = self.query_one(f"#name-{index}", Input)
            field.disabled = index not in selected
            if index in selected and index not in self._edited:
                proposal = proposals[selected.index(index)]
                self._proposals[index] = proposal
                field.value = proposal

    @on(Checkbox.Changed)
    def _toggled(self) -> None:
        self._propose()
        self.query_one("#problem", Static).update("")

    @on(Input.Changed)
    def _renamed(self, event: Input.Changed) -> None:
        index = int(str(event.input.id).removeprefix("name-"))
        if event.value != self._proposals.get(index):
            self._edited.add(index)

    @on(Input.Submitted)
    def _submitted(self) -> None:
        self._submit()

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "ok":
            self._submit()
        else:
            self.dismiss(None)

    def _submit(self) -> None:
        problem = self.query_one("#problem", Static)
        selected = self._selected()
        if not selected:
            if self.install:
                self.dismiss(())
                return
            problem.update("Select at least one executable, or press Escape to cancel.")
            return
        names: list[str] = []
        for index in selected:
            field = self.query_one(f"#name-{index}", Input)
            name = field.value.strip()
            reason = _launcher_name_problem(name, names, shortcuts=self.shortcuts)
            if reason is not None:
                problem.update(Text(reason))
                field.focus()
                return
            names.append(name)
        self.dismiss(tuple(zip(names, (self.candidates[index] for index in selected), strict=True)))

    def action_cancel(self) -> None:
        self.dismiss(None)


CONFIRM_REMOVAL = "confirm"
"""Answer of :class:`HandoffDialog` when the user asks to confirm the removal."""


class HandoffDialog(Dialog[str | None]):
    """Show the command that removes a system package and records it, with copy and confirm actions.

    ``c`` copies the command through the terminal (OSC 52); the confirm action answers
    :data:`CONFIRM_REMOVAL`; Escape closes the dialog and answers ``None``.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("c", "copy", "Copy"),
        Binding("f", "confirm", "Confirm removal"),
        Binding("escape", "close", "Close"),
    ]

    def __init__(self, label: str, command: str) -> None:
        super().__init__()
        self.label = label
        self.command = command

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(Text(f"Remove {self.label}"), classes="title")
            yield Static(
                Text(
                    "gitnest does not remove system packages. Run this command in a shell; it removes the "
                    "package and then confirms the removal to gitnest. Or remove the package your own way "
                    "and press f here."
                )
            )
            yield Static(Text(self.command), classes="command", id="command")
            with Horizontal(classes="buttons"):
                yield Button("Close (Esc)", id="close")
                yield Button("Copy (c)", id="copy")
                yield Button("Confirm removal (f)", id="confirm", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#copy", Button).focus()

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "copy":
            self.action_copy()
        elif event.button.id == "confirm":
            self.action_confirm()
        else:
            self.action_close()

    def action_copy(self) -> None:
        self.app.copy_to_clipboard(self.command)
        self.app.notify(
            "Copied the command. Some terminals ignore clipboard requests; select the text instead.",
            markup=False,
        )

    def action_confirm(self) -> None:
        self.dismiss(CONFIRM_REMOVAL)

    def action_close(self) -> None:
        self.dismiss(None)


class HelpDialog(Dialog[None]):
    """List every key of the main screen and its action; Escape, ``?``, or ``q`` closes it."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "close", "Close"),
        Binding("question_mark", "close", "Close", show=False),
        Binding("q", "close", "Close", show=False),
    ]

    def compose(self) -> ComposeResult:
        width = max(len(key) for key, _action in KEYS)
        lines = [f"{key:<{width}}  {action}" for key, action in KEYS]
        lines.append("")
        lines.append("Install panel: Enter in a field checks, Tab reaches the actions, Escape")
        lines.append("  cancels a download or closes the panel.")
        lines.append("Dialogs: Tab moves between buttons, Enter presses one, Escape cancels.")
        lines.append("Confirmations: y confirms, n cancels. The mouse works too.")
        lines.append("Scripts keep using the CLI: gitnest --help lists its commands.")
        with Vertical():
            yield Label("gitnest keys", classes="title")
            with VerticalScroll():
                yield Static(Text("\n".join(lines)), id="keys")
            with Horizontal(classes="buttons"):
                yield Button("Close (Esc)", id="close")

    def on_mount(self) -> None:
        self.query_one("#close", Button).focus()

    def on_button_pressed(self) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)
