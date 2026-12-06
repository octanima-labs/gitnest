import logging
import os

import pytest

from gtr import ui

# The integration suite writes to the real HOME and needs network access; it runs
# only inside its Docker image (tests/integration/run.sh sets GTR_INTEGRATION=1).
collect_ignore = [] if os.environ.get("GTR_INTEGRATION") == "1" else ["integration"]


@pytest.fixture(autouse=True)
def _restore_ui_state():
    """Undo ``ui.configure()`` (called by every ``main()``) so logging state never leaks between tests."""
    root = logging.getLogger()
    gtr_logger = logging.getLogger("gtr")
    handlers, level, gtr_level = root.handlers[:], root.level, gtr_logger.level
    width = ui.CONSOLE._width
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    gtr_logger.setLevel(gtr_level)
    ui.CONSOLE._width = width
    ui._State.configured = False
    ui._State.indicators = False
    ui._State.attached = False
    ui._State.reporter = None
    ui._State.active.clear()
