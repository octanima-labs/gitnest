"""View model of the terminal UI: apps, their versions, and which actions apply to them.

Everything here is plain data and pure rules built on the library (:func:`gitnest.list_apps` and
:func:`gitnest.installed_versions`), so it is tested without a terminal and imports no Textual.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from ..digests import Verification
from ..metadata import InstallRecord, make_repo_key
from ..remotes import Remote, explain_http_error, tag_dir_name
from ..utils import (
    INSTALL_SYSTEM_PACKAGE,
    SWITCHABLE_KINDS,
    UPDATABLE_KINDS,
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

EMPTY_MESSAGE = "No apps found. Install one with: gitnest install -D PROVIDER/OWNER/REPO"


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
    """Release channel recorded by ``gitnest install -D`` (``stable`` or ``prerelease``), else ``None``."""
    launchers: tuple[Path, ...] = ()
    shortcuts: tuple[Path, ...] = ()
    switchable: bool = False
    """Whether the kind can switch versions (see :data:`gitnest.utils.SWITCHABLE_KINDS`)."""
    path: Path | None = None
    """Install destination, or the downloaded tag directory."""
    installed_at: str | None = None
    package_name: str | None = None
    """Package name of a system package version."""
    verification: Verification | None = None
    """SHA-256 outcome of an installed version (``unknown`` for older records); ``None`` for downloads."""

    @property
    def installed(self) -> bool:
        """``True`` for versions with an install record, including missing ones."""
        return self.state != DOWNLOADED

    @property
    def system_package(self) -> bool:
        """``True`` for ``.deb``/``.rpm`` versions, which gitnest hands off to the package manager."""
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
    """Every app found in ``APP_DIR`` plus the warnings ``gitnest list`` reports."""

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
        verification=Verification.from_record(record.data),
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
        return f"{version.kind} installs cannot switch versions; only archives, AppImages, bare executables, and standalone Windows executables can."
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


# --- install panel --------------------------------------------------------------------


class PanelState(StrEnum):
    """States of the install panel."""

    EDITING = "editing"
    CHECKING = "checking"
    CHECKED = "checked"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


_TRANSITIONS: dict[tuple[PanelState, str], PanelState] = {
    **{(state, "edit"): PanelState.EDITING for state in PanelState if state not in {PanelState.CHECKING, PanelState.RUNNING}},
    **{(state, "check"): PanelState.CHECKING for state in PanelState if state not in {PanelState.CHECKING, PanelState.RUNNING}},
    (PanelState.CHECKING, "checked"): PanelState.CHECKED,
    (PanelState.CHECKING, "failed"): PanelState.FAILED,
    (PanelState.CHECKED, "run"): PanelState.RUNNING,
    (PanelState.RUNNING, "done"): PanelState.DONE,
    (PanelState.RUNNING, "failed"): PanelState.FAILED,
    (PanelState.RUNNING, "cancelled"): PanelState.CHECKED,
}


def panel_transition(state: PanelState, event: str) -> PanelState:
    """Return the panel state after ``event``.

    Events: ``edit``, ``check``, ``checked``, ``run``, ``done``, ``failed``, and ``cancelled`` (a
    cancelled download returns to the checked result). Editing returns to
    :attr:`PanelState.EDITING` and clears the result, so every action follows a check of the
    current inputs; nothing can be edited or checked while a check or action runs.

    :raises ValueError: for an event the state does not accept.
    """
    try:
        return _TRANSITIONS[(state, event)]
    except KeyError:
        raise ValueError(f"The install panel cannot {event} while {state}") from None


DOWNLOAD = "download"
"""Download the checked asset only, as ``gitnest download``."""
INSTALL = "install"
"""Install the checked asset as the app's first version, as ``gitnest install -D``."""
UPDATE = "update"
"""Install it as the new version, as ``gitnest install --update -D``."""
SIDE_BY_SIDE = "side_by_side"
"""Install it beside the installed versions, inactive."""
SWITCH = "switch"
"""Make the installed checked tag active, as ``gitnest switch``."""

ACTION_LABELS = {
    DOWNLOAD: "Download",
    INSTALL: "Install",
    UPDATE: "Update",
    SIDE_BY_SIDE: "Install side by side",
    SWITCH: "Switch",
}


@dataclass(frozen=True)
class Offer:
    """What the install panel offers after a check: actions, or a notice explaining why none."""

    actions: tuple[str, ...] = ()
    notice: str | None = None


def carry_over(app: AppView | None) -> VersionView | None:
    """Return the installed version whose settings an update keeps: the active one, else the newest."""
    if app is None or not app.installed:
        return None
    return app.active or app.installed[0]


def checks_as_update(app: AppView | None) -> bool:
    """Whether the panel checks and installs as an update: the app has a version an update can follow.

    Kinds that cannot be updated (wheels in a virtual environment, app bundles, Windows installers)
    are installed as new versions instead.
    """
    version = carry_over(app)
    return version is not None and version.kind in UPDATABLE_KINDS | {INSTALL_SYSTEM_PACKAGE}


def offered_actions(report: Mapping[str, Any], app: AppView | None, asset: str | None) -> Offer:
    """Return the actions that fit a check ``report`` (``AssetResolution.report()``) and the app's versions.

    ``asset`` is the file the actions would download: the selected asset, the one picked among tied
    candidates, or the source archive; ``None`` while nothing fits or a tie is not picked yet.
    When the report's ``digest`` says required verification blocks the file, Download, Install,
    Update, and Install side by side are withheld with the reason; Switch stays available.
    """
    offer = _offered_actions(report, app, asset)
    digest = report.get("digest")
    if asset is None or not isinstance(digest, Mapping) or not digest.get("blocked"):
        return offer
    reason = (
        f"No SHA-256 digest is available for {asset} and verification is required: enter the SHA-256 "
        "you trust, or turn off Require digest."
    )
    actions = tuple(action for action in offer.actions if action == SWITCH)
    return Offer(actions=actions, notice=f"{offer.notice} {reason}" if offer.notice else reason)


def digest_line(digest: Mapping[str, Any] | None) -> str | None:
    """Return the summary line naming the digest a check found (see :meth:`gitnest.DigestPlan.report`)."""
    if digest is None:
        return None
    if digest.get("expected"):
        source = f"{digest['source']} {digest['checksum_file']}" if digest.get("checksum_file") else digest["source"]
        return f"Digest: {source} ({digest['expected']})"
    if digest.get("blocked"):
        return "Digest: none available; required verification blocks this file"
    return "Digest: none available; the file would be unverified"


def _offered_actions(report: Mapping[str, Any], app: AppView | None, asset: str | None) -> Offer:
    if asset is None:
        if report.get("result") == "ambiguous":
            return Offer(notice="Several assets fit equally: pick one in the list.")
        return Offer(notice="No asset fits this machine; the reasons are listed above.")
    tag = tag_dir_name(str(report["release"]))
    installed = [version for version in (app.installed if app is not None else ()) if version.tag == tag]
    key = app.repo_key if app is not None else ""
    if installed:
        version = installed[0]
        if version.state == ACTIVE:
            return Offer(notice=f"{key} {tag} is installed and active; nothing to do.")
        if version.state == MISSING:
            return Offer(notice=f"{key} {tag} is recorded but its directory is gone; uninstall it first (u).")
        if not version.switchable:
            return Offer(notice=f"{key} {tag} is already installed as a {version.kind} install.")
        return Offer(actions=(DOWNLOAD, SWITCH), notice=f"{key} {tag} is installed but inactive.")
    if not checks_as_update(app):
        return Offer(actions=(DOWNLOAD, INSTALL))
    carried = carry_over(app)
    if carried is not None and carried.switchable:
        return Offer(actions=(DOWNLOAD, UPDATE, SIDE_BY_SIDE))
    return Offer(actions=(DOWNLOAD, UPDATE))
