"""User configuration and the directories derived from it.

:data:`CONF` reads ``conf.yaml`` from the platform user configuration directory
(``$XDG_CONFIG_HOME/gitnest/conf.yaml``, usually ``~/.config/gitnest/conf.yaml``),
above read-only system files in ``$XDG_CONFIG_DIRS`` (``/etc/xdg/gitnest/conf.yaml``).
Files load on first access, so a malformed file does not break ``--help`` or
``gitnest config``. Edit the user file with ``gitnest config``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol

from confease import Confease

APP_NAME = "gitnest"
DEFAULT_APP_DIR = "~/.gitnest"
DEFAULT_KEEP_VERSIONS = 3

# Confease resolves the platform user file (e.g. ~/.config/gitnest/conf.yaml) and read-only system files.
# `items` are the defaults and also the commented template `gitnest config` shows for a missing file.
CONF = Confease.for_app(
    APP_NAME,
    filename="conf.yaml",
    autoload=False,
    items={
        "APP_DIR": DEFAULT_APP_DIR,
        # Launcher directory; unset means $XDG_BIN_HOME, else ~/.local/bin.
        "BIN_DIR": None,
        # Installed versions kept per app (switchable kinds); null keeps every version.
        "KEEP_VERSIONS": DEFAULT_KEEP_VERSIONS,
        # Fail instead of installing files without an expected SHA-256 digest (like --require-digest).
        "REQUIRE_DIGEST": False,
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
"""The gitnest configuration (a Confease instance); read values with ``CONF.get("KEY")``.

Keys: ``APP_DIR``, ``BIN_DIR``, ``KEEP_VERSIONS``, ``REQUIRE_DIGEST``, ``github.token``, ``gitlab.token``,
``gitea.token``, ``assets.<os>.preferred_extensions``/``preferred_variants``, and custom
provider entries ``NAME.url``/``provider``/``api_url``/``token``.

Tokens are read through :func:`gitnest.remotes.token_for`, where the environment
variables ``GH_TOKEN``, then ``GITHUB_TOKEN`` (github.com only), and ``GITLAB_TOKEN``
(gitlab.com only) take precedence over ``github.token`` and ``gitlab.token``.
"""


class _ConfigReader(Protocol):
    def get(self, key: str) -> object: ...


def app_dir(conf: _ConfigReader) -> Path:
    """Return the app directory from ``APP_DIR`` in ``conf``, defaulting to ``~/.gitnest``.

    Callers pass their own module-level ``CONF`` so tests can replace it per module.
    """
    return Path(str(conf.get("APP_DIR") or DEFAULT_APP_DIR)).expanduser()


def keep_versions(conf: _ConfigReader) -> int | None:
    """Return ``KEEP_VERSIONS`` from ``conf``: how many versions of an app stay installed, ``None`` for all.

    :raises ValueError: naming the setting when it is not a whole number of at least 1 or null.
    """
    value = conf.get("KEEP_VERSIONS")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(
            f"Invalid KEEP_VERSIONS setting: {value!r}. Use a whole number of at least 1, or null to keep "
            "every installed version (gitnest config)."
        )
    return value


def require_digest(conf: _ConfigReader) -> bool:
    """Return ``REQUIRE_DIGEST`` from ``conf``: whether files without an expected digest fail; default ``False``.

    :raises ValueError: naming the setting when it is neither ``true``, ``false``, nor null.
    """
    value = conf.get("REQUIRE_DIGEST")
    if value is None or value is False:
        return False
    if value is True:
        return True
    raise ValueError(f"Invalid REQUIRE_DIGEST setting: {value!r}. Use true or false (gitnest config).")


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
