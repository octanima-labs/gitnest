from __future__ import annotations

from confease import Confease

APP_NAME = "gtr"

# Confease resolves the platform user file (e.g. ~/.config/gtr/conf.yaml) and read-only system files.
CONF = Confease.for_app(
    APP_NAME,
    filename="conf.yaml",
    autoload=False,
    items={
        "APP_DIR": "~/Apps",
        "github": {"token": None},
        "gitlab": {"token": None},
        "gitea": {"token": None},
    },
)
