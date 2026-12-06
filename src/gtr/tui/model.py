"""View model of the terminal UI: apps, their versions, and which actions apply to them.

Everything here is plain data and pure rules built on the library (:func:`gtr.list_apps` and
:func:`gtr.installed_versions`), so it is tested without a terminal and imports no Textual.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from ..metadata import InstallRecord, make_repo_key
from ..remotes import Remote, explain_http_error
from ..utils import (
    INSTALL_SYSTEM_PACKAGE,
    SWITCHABLE_KINDS,
    ListItemInfo,
    RepoListInfo,
    installed_versions,
    list_apps,
)

ACTIVE = "active"
"""State of an installed version that owns the app's launchers or shortcuts."""
INSTALLED = "installed"
"""State of an installed version that is not active."""
DOWNLOADED = "downloaded"
"""State of a downloaded tag directory that no install record uses."""
MISSING = "missing"
"""State of an install record whose directory is gone."""

STATE_LABELS = {
    ACTIVE: "● active",
    INSTALLED: "○ installed",
    DOWNLOADED: "↓ downloaded",
    MISSING: "✗ missing",
}
"""Symbol and word for each state, so states never depend on color alone."""

EMPTY_MESSAGE = "No apps found. Install one with: gtr install -D PROVIDER/OWNER/REPO"


@dataclass(frozen=True)
class VersionView:
    """One version of an app: an install record, or a downloaded-only tag directory."""

    tag: str
    state: str
    """:data:`ACTIVE`, :data:`INSTALLED`, :data:`DOWNLOADED`, or :data:`MISSING`."""
    kind: str
    """Install kind (``archive``, ``pipx``, ...), or the content kind of a downloaded directory."""
    install_id: str | None = None
    """Install record ID; ``None`` for downloaded-only versions."""
    origin: str | None = None
    channel: str | None = None
    """Release channel recorded by ``gtr install -D`` (``stable`` or ``prerelease``), else ``None``."""
    launchers: tuple[Path, ...] = ()
    shortcuts: tuple[Path, ...] = ()
    switchable: bool = False
    """Whether the kind can switch versions (see :data:`gtr.utils.SWITCHABLE_KINDS`)."""
    path: Path | None = None
    """Install destination, or the downloaded tag directory."""
    installed_at: str | None = None
    package_name: str | None = None
    """Package name of a system package version."""

    @property
    def installed(self) -> bool:
        """``True`` for versions with an install record, including missing ones."""
        return self.state != DOWNLOADED

    @property
    def system_package(self) -> bool:
        """``True`` for ``.deb``/``.rpm`` versions, which gtr hands off to the package manager."""
        return self.kind == INSTALL_SYSTEM_PACKAGE


@dataclass(frozen=True)
class AppView:
    """One app (``PROVIDER/OWNER/REPO``) and its versions, newest installed first, then downloads."""

    repo_key: str
    provider: str
    owner: str
    repo: str
    versions: tuple[VersionView, ...]

    @property
    def installed(self) -> tuple[VersionView, ...]:
        """The versions that have install records."""
        return tuple(version for version in self.versions if version.installed)

    @property
    def active(self) -> VersionView | None:
        """The first active version, or ``None``."""
        return next((version for version in self.versions if version.state == ACTIVE), None)


@dataclass(frozen=True)
class BrowseModel:
    """Every app found in ``APP_DIR`` plus the warnings ``gtr list`` reports."""

    app_dir: Path
    apps: tuple[AppView, ...]
    notes: tuple[str, ...] = ()

    def app(self, repo_key: str | None) -> AppView | None:
        """Return the app with ``repo_key``, or ``None``."""
        return next((app for app in self.apps if app.repo_key == repo_key), None)


def _paths(record: InstallRecord, key: str) -> tuple[Path, ...]:
    values = record.data.get(key) or []
    return tuple(Path(str(value)) for value in values) if isinstance(values, list) else ()


def _text(record: InstallRecord, key: str) -> str | None:
    value = record.data.get(key)
    return str(value) if value not in (None, "") else None


def _channel(record: InstallRecord) -> str | None:
    selection = record.data.get("selection")
    channel = selection.get("channel") if isinstance(selection, dict) else None
    return str(channel) if channel else None


def _installed_view(record: InstallRecord) -> VersionView:
    launchers = _paths(record, "link_paths")
    shortcuts = _paths(record, "shortcut_paths")
    if not record.destination.exists():
        state = MISSING
    elif launchers or shortcuts:
        state = ACTIVE
    else:
        state = INSTALLED
    kind = str(record.data.get("kind") or "file")
    return VersionView(
        tag=record.tag,
        state=state,
        kind=kind,
        install_id=record.id,
        origin=_text(record, "origin"),
        channel=_channel(record),
        launchers=launchers,
        shortcuts=shortcuts,
        switchable=kind in SWITCHABLE_KINDS,
        path=record.destination,
        installed_at=_text(record, "installed_at"),
        package_name=_text(record, "package_name"),
    )


def _downloaded_items(repo: RepoListInfo) -> list[ListItemInfo]:
    return [item for tag in repo.tags for item in tag.items if not item.installed]


def _app_view(provider: str, repo: RepoListInfo) -> AppView:
    repo_key = make_repo_key(provider, repo.owner, repo.name)
    has_records = any(item.installed for tag in repo.tags for item in tag.items)
    records = installed_versions(repo_key) if has_records else []
    versions = [_installed_view(record) for record in reversed(records)]
    used = {record.destination.resolve() for record in records}
    downloads = [
        VersionView(tag=item.name, state=DOWNLOADED, kind=item.kind, path=item.path)
        for item in _downloaded_items(repo)
        if item.path is not None and item.path.resolve() not in used
    ]
    downloads.sort(key=lambda version: version.tag, reverse=True)
    return AppView(
        repo_key=repo_key,
        provider=provider,
        owner=repo.owner,
        repo=repo.name,
        versions=(*versions, *downloads),
    )


def load_model() -> BrowseModel:
    """Read ``APP_DIR`` and its install records into a :class:`BrowseModel`.

    :raises ValueError: when ``installs.yaml`` cannot be read.
    """
    listing = list_apps()
    apps = [
        _app_view(provider.name, repo)
        for provider in listing.providers
        for owner in provider.owners
        for repo in owner.repos
    ]
    return BrowseModel(app_dir=listing.app_dir, apps=tuple(apps), notes=listing.notes)


def filter_apps(apps: Sequence[AppView], text: str) -> tuple[AppView, ...]:
    """Return the apps whose ``PROVIDER/OWNER/REPO`` contains ``text``, ignoring case; blank keeps all."""
    needle = text.strip().casefold()
    return tuple(app for app in apps if needle in app.repo_key.casefold())


def _label(app: AppView, version: VersionView) -> str:
    return f"{app.repo_key} {version.tag}"


def switch_problem(app: AppView, version: VersionView) -> str | None:
    """Return why ``version`` cannot become the active version, or ``None`` when it can."""
    label = _label(app, version)
    if version.state == DOWNLOADED:
        return f"{label} is downloaded only; install it before switching to it."
    if version.state == MISSING:
        return f"{label} is missing: its directory {version.path} is gone."
    if not version.switchable:
        return f"{version.kind} installs cannot switch versions; only archives, AppImages, and standalone Windows executables can."
    if version.state == ACTIVE and all(other.state != ACTIVE for other in app.versions if other is not version):
        return f"{label} is already active."
    blocking = next((other for other in app.versions if other.state == ACTIVE and not other.switchable), None)
    if blocking is not None:
        return f"{_label(app, blocking)} is active and is a {blocking.kind} install, which cannot switch versions."
    return None


def uninstall_problem(app: AppView, version: VersionView) -> str | None:
    """Return why ``version`` cannot be uninstalled, or ``None`` when it can."""
    if version.state == DOWNLOADED:
        return f"{_label(app, version)} is downloaded only; press x to delete it."
    return None


def uninstall_app_problem(app: AppView) -> str | None:
    """Return why ``app`` cannot be uninstalled, or ``None`` when it has installed versions."""
    if not app.installed:
        return f"{app.repo_key} has no installed versions; press c to clean its downloads."
    return None


def delete_problem(app: AppView, version: VersionView) -> str | None:
    """Return why ``version``'s directory cannot be deleted as a download, or ``None`` when it can."""
    if version.state != DOWNLOADED:
        return f"{_label(app, version)} is installed; press u to uninstall it."
    return None


def clean_problem(app: AppView) -> str | None:
    """Return why ``app`` has nothing on disk to clean, or ``None`` when its downloads can be checked."""
    if all(version.state == MISSING for version in app.versions):
        return f"{app.repo_key} has no directories on disk to clean."
    return None


def display_path(path: Path) -> str:
    """Return ``path`` with the home directory shortened to ``~``."""
    try:
        relative = path.relative_to(Path.home())
    except ValueError:
        return str(path)
    return str(Path("~").joinpath(relative))


def origin_label(origin: str | None) -> str:
    """Return the host of a URL origin, the origin text itself, or ``""`` without one."""
    if origin is None:
        return ""
    return urlsplit(origin).netloc if Remote.is_url(origin) else origin


def error_text(error: BaseException) -> str:
    """Return the message of ``error`` and its notes, one per line, as the CLI reports them.

    HTTP errors of a provider instance get the CLI's explanation of the likely cause.
    """
    message = str(error) or type(error).__name__
    if isinstance(error, requests.HTTPError):
        message = explain_http_error(error) or message
    notes: Any = getattr(error, "__notes__", ())
    return "\n".join((message, *notes))
