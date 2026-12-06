"""The gitnest terminal UI: browse installed and downloaded apps and switch, uninstall, or clean them.

``gitnest`` without a command opens it on an interactive terminal. :mod:`gitnest.tui.model` holds the
Textual-free view model and action rules; :mod:`gitnest.tui.app` and :mod:`gitnest.tui.dialogs` hold the
Textual application. Textual is imported only when :func:`run` is called.
"""

from __future__ import annotations

from .. import ui

__all__ = ["run"]


def run() -> None:
    """Run the terminal UI until the user quits; it needs stdin and stdout on an interactive terminal.

    The UI lists the apps in ``APP_DIR`` grouped by provider and owner, shows each app's versions
    (active, installed, downloaded only, or missing), and switches, uninstalls, deletes, or cleans
    them with the same rules and results as the CLI commands. While it runs, gitnest's log records go
    to its log pane and nothing else writes to the terminal; afterwards they go to stderr again.
    """
    from .app import GitnestApp

    app = GitnestApp()
    ui.attach_handler(app.handler)
    try:
        app.run()
    finally:
        ui.configure(ui.NORMAL)
