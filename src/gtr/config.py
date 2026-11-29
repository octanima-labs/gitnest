from __future__ import annotations

from confease import Confease

APP_NAME = "gtr"

CONF = Confease(
    f"~/.config/{APP_NAME}/conf.yaml",
    autoload=False,
    items={
        "APP_DIR": "~/Apps",
        "github": {"token": None},
        "gitlab": {"token": None},
        "gitea": {"token": None},
        "custom_repo": {
            "url": "https://punki.dominus.local/owner/provider",
            "provider": "gitea",
        },
    },
)
