from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from confease import Confease

APP_NAME = "gtr"
DEFAULT_APP_DIR = "~/Apps"

CONF = Confease(
    f"~/.config/{APP_NAME}/conf.yaml",
    APP_DIR=DEFAULT_APP_DIR,
    github={'token': None},
    gitlab={'token': None},
    gitea={'token': None},
    custom_repo={
        'url': 'https://ab.dominus.local/owner/provider',
        'provider': 'gitea'
    }
)


@dataclass(frozen=True)
class ProviderConfig:
    token: str | None = None


@dataclass(frozen=True)
class CustomRepoConfig:
    name: str | None
    url: str
    provider: str


@dataclass(frozen=True)
class GtrConfig:
    app_dir: Path = field(default_factory=lambda: Path(DEFAULT_APP_DIR).expanduser())
    github: ProviderConfig = field(default_factory=ProviderConfig)
    gitlab: ProviderConfig = field(default_factory=ProviderConfig)
    gitea: ProviderConfig = field(default_factory=ProviderConfig)
    custom_repos: tuple[CustomRepoConfig, ...] = ()

    def token_for(self, provider: str) -> str | None:
        provider_config = getattr(self, provider, None)
        if not isinstance(provider_config, ProviderConfig):
            return None
        return provider_config.token or None


def _read_value(source: Any, *keys: str) -> Any | None:
    value = source
    for key in keys:
        if value is None:
            return None
        if isinstance(value, Mapping):
            value = value.get(key)
        elif hasattr(value, "get"):
            value = value.get(key)
        else:
            value = getattr(value, key, None)
    return value


def _provider_config(source: Any, provider: str) -> ProviderConfig:
    token = _read_value(source, provider, "token")
    return ProviderConfig(token=str(token) if token else None)


def _custom_repo(name: str | None, value: Any) -> CustomRepoConfig | None:
    url = _read_value(value, "url")
    provider = _read_value(value, "provider")
    if not isinstance(url, str) or not isinstance(provider, str):
        return None
    return CustomRepoConfig(name=name, url=url, provider=provider)


def _custom_repos(source: Any) -> tuple[CustomRepoConfig, ...]:
    custom = _read_value(source, "custom_repos")
    if custom is None or isinstance(custom, str):
        return ()
    if isinstance(custom, Mapping):
        repos = [_custom_repo(str(name), value) for name, value in custom.items()]
    elif isinstance(custom, Iterable):
        repos = [_custom_repo(None, value) for value in custom]
    else:
        return ()
    return tuple(repo for repo in repos if repo is not None)


def load_config(source: Any | None = None) -> GtrConfig:
    source = CONF if source is None else source
    app_dir = _read_value(source, "APP_DIR") or _read_value(source, "app_dir") or DEFAULT_APP_DIR
    return GtrConfig(
        app_dir=Path(str(app_dir)).expanduser(),
        github=_provider_config(source, "github"),
        gitlab=_provider_config(source, "gitlab"),
        gitea=_provider_config(source, "gitea"),
        custom_repos=_custom_repos(source),
    )


def get_config() -> GtrConfig:
    return load_config()
