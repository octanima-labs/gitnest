from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol

from confease import Confease

APP_NAME = "gtr"
DEFAULT_APP_DIR = "~/.gtr"

# Confease resolves the platform user file (e.g. ~/.config/gtr/conf.yaml) and read-only system files.
CONF = Confease.for_app(
    APP_NAME,
    filename="conf.yaml",
    autoload=False,
    items={
        "APP_DIR": DEFAULT_APP_DIR,
        # Launcher directory; unset means $XDG_BIN_HOME, else ~/.local/bin.
        "BIN_DIR": None,
        "github": {"token": None},
        "gitlab": {"token": None},
        "gitea": {"token": None},
        # Per-OS asset preferences: extensions are tried in order like --ext; variants only break ties.
        "assets": {
            "linux": {"preferred_extensions": [], "preferred_variants": []},
            "windows": {"preferred_extensions": [], "preferred_variants": ["msvc"]},
            "macos": {"preferred_extensions": [], "preferred_variants": []},
        },
    },
)


class _ConfigReader(Protocol):
    def get(self, key: str) -> object: ...


def app_dir(conf: _ConfigReader) -> Path:
    """Return the app directory from ``APP_DIR`` in ``conf``, defaulting to ``~/.gtr``.

    Callers pass their own module-level ``CONF`` so tests can replace it per module.
    """
    return Path(str(conf.get("APP_DIR") or DEFAULT_APP_DIR)).expanduser()


def bin_dir(conf: _ConfigReader) -> Path:
    """Return the launcher directory: ``BIN_DIR`` from ``conf``, else ``$XDG_BIN_HOME``, else ``~/.local/bin``.

    The same order applies on every OS; on Windows the default is ``%USERPROFILE%\\.local\\bin``.
    """
    configured = conf.get("BIN_DIR")
    if configured:
        return Path(str(configured)).expanduser()
    xdg_bin_home = os.environ.get("XDG_BIN_HOME")
    if xdg_bin_home:
        return Path(xdg_bin_home).expanduser()
    return Path.home().joinpath(".local", "bin")
