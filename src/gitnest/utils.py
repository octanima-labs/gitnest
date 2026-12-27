"""Install, update, switch, uninstall, list, and clean apps in ``APP_DIR``.

These functions are the operations behind the CLI commands; the CLI adds only argument
parsing, questions, and output. They never prompt: where the CLI asks (asset ties,
launcher names, confirmations), they take callbacks (``choose``, ``choose_links``) or
explicit flags (``yes``), and otherwise raise ``ValueError`` before changing anything.

Every successful top-level install writes a record to ``APP_DIR/installs.yaml``
(see :mod:`gitnest.metadata`); results are frozen dataclasses such as :class:`InstallInfo`.

Example::

    from gitnest import install_from_url, list_apps, switch, uninstall

    result = install_from_url("github/sharkdp/fd")  # newest stable release for this machine
    switch("fd", "v9.0.0")                          # roll back to an installed version
    uninstall("fd", yes=True)                       # every installed version
"""

from __future__ import annotations

import configparser
import glob
import logging
import os
import posixpath
import re
import shlex
import tarfile
import tempfile
import zipfile
from collections.abc import Callable, Iterable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from shutil import copyfile, move, rmtree
import subprocess
import sys
from typing import IO, Any, Literal

from packaging.utils import InvalidWheelFilename, parse_wheel_filename

from .config import CONF, app_dir as config_app_dir, bin_dir as config_bin_dir, keep_versions as config_keep_versions
from .config import require_digest as config_require_digest
from .digests import (
    SOURCE_USER,
    ChecksumFileError as ChecksumFileError,  # noqa: PLC0414 - re-exported for library callers
    DigestConflictError as DigestConflictError,  # noqa: PLC0414 - re-exported for library callers
    DigestMismatchError,
    DigestRequiredError,
    ExpectedDigest,
    Verification,
    file_sha256,
    parse_sha256,
)
from .metadata import (
    METADATA_FILENAME,
    InstallMetadata,
    InstallRecord,
    delete_install_record,
    installed_records,
    load_metadata,
    make_repo_key,
    match_repo_key,
    new_install_id,
    record_install,
    resolve_repo_key,
    save_metadata,
)
from .platforms import (
    CHANNEL_PRERELEASE,
    AssetSelectionError,
    Platform,
    SelectionInputs,
    asset_extension,
    pattern_extension,
    resolve_platform,
)
from .remotes import (
    AssetInfo,
    AssetResolution,
    DownloadInfo,
    PARTIAL_SUFFIX,
    ReleaseRemote,
    Remote,
    RemoteURLTarget,
    check_owner,
    format_target,
    log_verification,
    owner_from_dir,
    path_segment,
    providers,
    release_dir,
    require_release_support,
    tag_dir_name,
)
from . import installers, platforms, syspkg, ui

log = logging.getLogger(__name__)

INSTALL_ARCHIVE = "archive"
INSTALL_WINDOWS_EXECUTABLE = "windows_executable"
INSTALL_WINDOWS_INSTALLER = "windows_installer"
INSTALL_APPIMAGE = "appimage"
INSTALL_APP_BUNDLE = "app_bundle"
INSTALL_PYTHON_WHEEL = "python_wheel"
INSTALL_PIPX = "pipx"
INSTALL_SYSTEM_PACKAGE = "system_package"
INSTALL_EXECUTABLE = platforms.EXECUTABLE_KIND
"""Install kind of bare executables: one native program file without an extension (Linux, macOS)."""
WINDOWS_EXECUTABLE_SUFFIXES = {".exe", ".bat", ".cmd", ".ps1"}
PIPX_EXTENSIONS = [".tar", ".tgz", ".tar.gz", ".zip", ".whl"]
EXTRACT_CHUNK_SIZE = 1024 * 1024
STDERR_FD = 2  # the process-level stderr; sys.stderr may be a wrapper without a file descriptor
ZIP_UNIX_SYSTEM = 3  # ZipInfo.create_system for Unix: the high 16 bits of external_attr hold st_mode
ICON_APPIMAGE = "appimage"
ICON_ARCHIVE = "archive"
ICON_OPTION = "option"
ICON_SUFFIXES = (".svg", ".png", ".xpm")
"""Image types a shortcut icon may have, in order of preference."""
ICON_COPY_STEM = ".gitnest-icon"
"""Copied icons are stored as ``DESTINATION/.gitnest-icon.EXT``."""
DEFAULT_CATEGORIES = "Utility;"
APPIMAGE_EXTRACT_TIMEOUT = 30
"""Seconds one ``--appimage-extract`` call may take before gitnest gives up on the icon."""
APPIMAGE_EXTRACT_CALLS = 6
"""Most ``--appimage-extract`` calls one AppImage metadata read makes."""
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class ShortcutMetadata:
    """What a version's Linux user-menu shortcuts show besides ``Name`` and ``Exec``.

    Every installed version keeps its own value in its install record; creating or switching
    launchers writes it into the version's desktop entries. Windows and macOS shortcuts ignore it.
    """

    icon_path: Path | None = None
    """Absolute path of the icon image, written as ``Icon=``; ``None`` for no icon."""
    icon_source: str | None = None
    """``appimage`` (read from the AppImage), ``archive`` (shipped in the archive), or ``option``
    (``--icon``); ``None`` without an icon."""
    startup_wm_class: str | None = None
    """``StartupWMClass`` from the app's desktop entry, which matches running windows to the shortcut."""
    categories: str | None = None
    """``Categories`` from the app's desktop entry; ``None`` writes ``Utility;``."""

    @classmethod
    def from_record(cls, record: InstallRecord) -> ShortcutMetadata:
        """Return the metadata stored on ``record``; records without it give an empty value."""
        icon_path = record.data.get("icon_path")
        return cls(
            icon_path=Path(str(icon_path)) if icon_path else None,
            icon_source=_record_text(record, "icon_source"),
            startup_wm_class=_record_text(record, "startup_wm_class"),
            categories=_record_text(record, "categories"),
        )

    def store(self, record: InstallRecord) -> None:
        """Write this metadata into ``record``'s mapping; the caller saves the metadata file."""
        record.data["icon_path"] = str(self.icon_path) if self.icon_path is not None else None
        record.data["icon_source"] = self.icon_source
        record.data["startup_wm_class"] = self.startup_wm_class
        record.data["categories"] = self.categories


class InstallFailedError(RuntimeError):
    """An install whose pip or pipx run failed (non-zero exit code, or the tool could not start).

    Nothing was recorded and the source file was kept, so the install can be retried from it.
    The message names the command and its exit code; ``info`` is the result of the failed
    attempt (``exit_code`` is ``None`` when the tool could not start). Handoffs of system
    packages and Windows installers are successes and never raise it. The CLI reports it as a
    command failure (exit status 1, no ``--yaml`` document).
    """

    def __init__(self, info: InstallInfo) -> None:
        reason = info.notes[0] if info.notes else f"exit code {info.exit_code}"
        super().__init__(f"Install of {info.source_path.name} failed: {reason}. The source was kept: {info.source_path}")
        self.info = info


@dataclass(frozen=True)
class InstalledProgram:
    """A program Windows lists as installed (Settings > Apps), from the uninstall registry keys."""

    name: str
    """``DisplayName``."""
    version: str | None = None
    """``DisplayVersion``, or ``None`` when the entry has none."""


@dataclass(frozen=True)
class InstallInfo:
    """Result of :func:`install` and :func:`confirm_system_package`: what one install did.

    ``kind`` is ``archive``, ``appimage``, ``executable`` (a bare executable), ``windows_executable``,
    ``windows_installer``, ``app_bundle``, ``python_wheel``, ``pipx``, or ``system_package``. ``destination`` is the
    ``APP_DIR/PROVIDER/OWNER/REPO/TAG`` directory; ``link_paths`` and ``shortcut_paths`` are the
    launchers and user-menu shortcuts created for ``executable_paths``. Fields listed in the
    "Install result" table of the YAML reference belong to the CLI ``--yaml`` contract; the
    others (``process_id``) are informational.
    """

    source_path: Path
    destination: Path
    extracted_paths: tuple[Path, ...]
    kind: str
    executable_paths: tuple[Path, ...] = ()
    link_paths: tuple[Path, ...] = ()
    shortcut_paths: tuple[Path, ...] = ()
    notes: tuple[str, ...] = ()
    keep_source: bool = False
    source_removed: bool = False
    process_id: int | None = None
    exit_code: int | None = None
    success_verified: bool = False
    """``True`` for a Windows installer confirmed with ``program`` (``--program``), whose program
    Windows lists as installed."""
    verified: bool | None = None
    """For a ``windows_installer`` record: ``True`` when ``--program`` matched an installed program,
    ``False`` when it was recorded on acknowledgment alone; ``None`` for other kinds."""
    programs: tuple[InstalledProgram, ...] = ()
    """The installed programs ``--program`` matched (name and version); empty otherwise."""
    pipx_name: str | None = None
    """The pipx app (venv) name: the package name plus ``pipx_suffix``, as pipx reports it."""
    pipx_suffix: str | None = None
    package_name: str | None = None
    package_version: str | None = None
    package_manager: str | None = None
    venv: Path | None = None
    """Virtual environment root of a ``python_wheel`` install."""
    icon_path: Path | None = None
    """Icon of the Linux user-menu shortcuts this install created, or ``None`` (no icon, no
    shortcuts, or not Linux). An AppImage's icon is a copy inside ``destination``."""
    icon_source: str | None = None
    """``appimage``, ``archive``, or ``option`` (``icon=``/``--icon``); ``None`` without an icon."""
    startup_wm_class: str | None = None
    """``StartupWMClass`` written into the shortcuts; informational."""
    categories: str | None = None
    """``Categories`` from the app's desktop entry, or ``None`` for the default ``Utility;``; informational."""
    verification: Verification | None = None
    """SHA-256 outcome of the installed file, as recorded (``unknown`` for ``.app`` directories)."""

    @property
    def shortcut_metadata(self) -> ShortcutMetadata:
        """The icon and window-matching metadata as one value."""
        return ShortcutMetadata(self.icon_path, self.icon_source, self.startup_wm_class, self.categories)


@dataclass(frozen=True)
class RemovedVersionInfo:
    """One installed version removed by :func:`uninstall`, by an update, or by version retention.

    All fields except ``pipx_process_id`` and ``pipx_exit_code`` belong to the CLI ``--yaml``
    contract (the "Removed version" mapping).
    """

    tag: str
    install_id: str
    destination: Path
    keep_source: bool = False
    removed_paths: tuple[Path, ...] = ()
    """Removed launchers, shortcuts, and directories."""
    kept_paths: tuple[Path, ...] = ()
    """Paths left in place, each explained in ``notes``."""
    missing_paths: tuple[Path, ...] = ()
    """Recorded paths that were already gone."""
    pipx_name: str | None = None
    pipx_process_id: int | None = None
    pipx_exit_code: int | None = None
    metadata_removed: bool = False
    """``True`` when the record was deleted; ``False`` for a system package handoff."""
    notes: tuple[str, ...] = ()
    handoff: HandoffInfo | None = None
    """For a ``system_package`` record without ``confirm``: the package and the remove-and-confirm
    commands; the record is kept and ``metadata_removed`` is false. ``None`` otherwise."""


@dataclass(frozen=True)
class SwitchInfo:
    """Result of :func:`switch`: the version that now owns the app's launchers.

    Every field belongs to the CLI ``--yaml`` contract (the "Switch result" mapping).
    """

    provider: str
    owner: str
    repo: str
    tag: str
    """Tag of the now active version."""
    install_id: str
    previous_tag: str | None = None
    """Tag of the version that was active before, or ``None`` when none was."""
    previous_install_id: str | None = None
    link_paths: tuple[Path, ...] = ()
    """Launchers the active version owns."""
    shortcut_paths: tuple[Path, ...] = ()
    """User-menu shortcuts the active version owns."""
    notes: tuple[str, ...] = ()
    icon_path: Path | None = None
    """Icon the active version's Linux shortcuts show, or ``None``."""
    icon_source: str | None = None
    """``appimage``, ``archive``, or ``option``; ``None`` without an icon."""


@dataclass(frozen=True)
class UninstallInfo:
    """Result of :func:`uninstall`: the removed versions of one app and any promoted version.

    Every field belongs to the CLI ``--yaml`` contract (the "Uninstall result" mapping).
    """

    name: str
    """``name`` as given."""
    provider: str
    owner: str
    repo: str
    removed: tuple[RemovedVersionInfo, ...] = ()
    """One entry per removed version, including system package handoffs that keep their record."""
    promoted: SwitchInfo | None = None
    """The version made active after the active one was removed, or ``None``."""
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class UpdateInfo:
    """Result of :func:`update`.

    Switchable kinds are installed beside the old version and ``switch`` moves the launchers to
    them; other kinds replace the old version, which then appears in ``removed``. Every field
    belongs to the CLI ``--yaml`` contract (the "Update result" mapping).
    """

    provider: str
    owner: str
    repo: str
    new_tag: str
    install: InstallInfo
    """The new version's install result; launchers it got through the switch are in ``switch``."""
    switch: SwitchInfo | None = None
    """The switch to the new version, or ``None`` when nothing switched."""
    removed: tuple[RemovedVersionInfo, ...] = ()
    """Versions the update removed: by retention, or the replaced version of a kind that keeps one."""
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ListItemInfo:
    """One item of :func:`list_apps`: a downloaded tag directory or an installed record.

    Downloads have ``installed=False`` and ``content_counts`` (files per kind); their ``kind`` is
    the content kind, ``mixed``, or ``directory``. Installed records carry the record's
    ``install_id``, kind, paths, ``selection``, and ``origin``; ``missing`` marks a record whose
    destination is gone. Every field belongs to the CLI ``--yaml`` contract ("List item").
    """

    name: str
    kind: str
    path: Path | None
    installed: bool = False
    missing: bool = False
    install_id: str | None = None
    source_path: Path | None = None
    destination: Path | None = None
    content_counts: dict[str, int] | None = None
    selection: dict[str, Any] | None = None
    package_name: str | None = None
    package_version: str | None = None
    package_manager: str | None = None
    origin: str | None = None
    """Where an installed record's file came from; ``None`` for downloaded-only items."""
    active: bool = False
    """``True`` for an installed version that owns launchers or shortcuts; ``False`` for downloads."""
    verified: bool | None = None
    """For a ``windows_installer`` record: ``True`` when ``--program`` verified it, ``False`` when it was
    recorded on acknowledgment; ``None`` for other kinds and for records of earlier gitnest versions."""
    programs: tuple[InstalledProgram, ...] = ()
    """For a verified ``windows_installer`` record: the matched installed programs; empty otherwise."""
    verification: Verification | None = None
    """For an installed record: its SHA-256 outcome (``unknown`` for records of earlier gitnest
    versions); ``None`` for downloaded-only items."""


@dataclass(frozen=True)
class DownloadInstallInfo:
    """Result of :func:`install_from_url`: the download plus the install, update, or handoff."""

    download: DownloadInfo
    install: InstallInfo | None = None
    update: UpdateInfo | None = None
    handoff: HandoffInfo | None = None


@dataclass(frozen=True)
class HandoffInfo:
    """A system package or Windows installer step left to the user or the calling program.

    Run ``command`` to install (or remove) and then confirm, or run the step with your own
    tooling (for a Windows installer, ``installer_command`` or the installer with your own
    arguments) and then ``confirm_command`` alone. All fields belong to the CLI ``--yaml``
    contract.
    """

    command: str
    """The whole command line. For a system package, the package manager step joined with ``&&``
    to ``confirm_command`` (a POSIX shell line); for a Windows installer, ``installer_command``
    joined with ``;`` to ``confirm_command`` (a PowerShell line)."""
    confirm_command: str
    """The ``gitnest install --confirm`` or ``gitnest uninstall --confirm`` command alone."""
    kind: str = INSTALL_SYSTEM_PACKAGE
    """``system_package`` for a ``.deb``/``.rpm``, ``windows_installer`` for a Windows installer."""
    package_manager: str | None = None
    """``apt``, ``dnf``, or ``zypper``; ``None`` for a Windows installer."""
    package_name: str | None = None
    """The recorded package name; set for uninstall handoffs, ``None`` for install handoffs."""
    installer_command: str | None = None
    """For a Windows installer, the PowerShell ``Start-Process -Wait`` command that runs it and
    waits; ``None`` for system packages."""


@dataclass(frozen=True)
class _UrlPlan:
    remote: ReleaseRemote
    tag: str | None
    filename: str | None
    source_archive: bool
    platform: Platform | None
    ext: str | None
    filters: tuple[str, ...]
    old_record: InstallRecord | None
    locked_kind: str | None = None
    pattern: str | None = None
    prerelease: bool = False


@dataclass(frozen=True)
class TagListInfo:
    """A tag of a :class:`RepoListInfo` with its downloaded and installed items."""

    name: str
    path: Path | None
    items: tuple[ListItemInfo, ...]


@dataclass(frozen=True)
class RepoListInfo:
    """A repository of an :class:`OwnerListInfo` and its tags."""

    owner: str
    name: str
    tags: tuple[TagListInfo, ...]


@dataclass(frozen=True)
class OwnerListInfo:
    """An owner of a :class:`ProviderListInfo` and its repositories."""

    name: str
    repos: tuple[RepoListInfo, ...]


@dataclass(frozen=True)
class ProviderListInfo:
    """A provider instance of an :class:`AppListInfo` and its owners."""

    name: str
    owners: tuple[OwnerListInfo, ...]


@dataclass(frozen=True)
class AppListInfo:
    """Apps grouped by provider, owner, repository, and tag."""

    app_dir: Path
    installed_only: bool
    providers: tuple[ProviderListInfo, ...]
    notes: tuple[str, ...] = ()
    """Warnings such as launchers left behind by an interrupted switch; informational."""


@dataclass(frozen=True)
class CleanPath:
    """A download :func:`clean_downloads` deletes (or, in a dry run, would delete)."""

    path: Path
    """An unused tag directory, or a partial download (``*.part``) file."""
    size: int
    """Bytes of the regular files it holds; symbolic links are not followed."""


@dataclass(frozen=True)
class CleanInfo:
    """Result of :func:`plan_clean` and :func:`clean_downloads`.

    ``dry_run``, ``paths`` (with ``path`` and ``size``), and ``freed`` belong to the CLI ``--yaml``
    contract (the "Clean result" mapping); ``notes`` is informational.
    """

    dry_run: bool
    """``True`` when nothing was deleted and ``paths`` lists what would be."""
    paths: tuple[CleanPath, ...] = ()
    """Deleted paths, or with ``dry_run`` the paths that would be deleted."""
    freed: int = 0
    """Total bytes deleted; ``0`` for a dry run."""
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class InstallSource:
    """What :func:`install` would do with a local file, from :func:`check_install_source`."""

    path: Path
    """The file, as an absolute path."""
    provider: str
    owner: str
    repo: str
    tag: str
    destination: Path
    """``APP_DIR/PROVIDER/OWNER/REPO/TAG``, where the install goes."""
    kind: str
    """The install kind it would get: ``archive``, ``appimage``, ``pipx``, ``system_package``, ..."""
    verification: Verification | None = None
    """The file's SHA-256 outcome: ``verified`` against ``sha256``, ``unverified``, or ``unknown`` for directories."""

    @property
    def repo_key(self) -> str:
        """``PROVIDER/OWNER/REPO``."""
        return make_repo_key(self.provider, self.owner, self.repo)

    @property
    def system_package(self) -> bool:
        """``True`` for ``.deb``/``.rpm`` files, which install through a handoff and ``--confirm``."""
        return self.kind == INSTALL_SYSTEM_PACKAGE

    @property
    def windows_installer(self) -> bool:
        """``True`` for Windows installers, which gitnest never runs: they install through a handoff and ``--confirm``."""
        return self.kind == INSTALL_WINDOWS_INSTALLER


@dataclass(frozen=True)
class EnsurePathInfo:
    """Result of :func:`ensure_path`.

    ``target_path`` is the launcher directory. ``method`` says how it reaches PATH:
    ``environment`` (already on PATH), ``shell_file`` (``modified_path`` is the startup file),
    ``powershell_profile``, or ``windows_registry`` (``registry_key``). Every field belongs to
    the CLI ``--yaml`` contract ("PATH setup").
    """

    target_path: Path
    changed: bool
    already_configured: bool
    method: str
    modified_path: Path | None = None
    registry_key: str | None = None
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ArchiveMember:
    name: str
    path: PurePosixPath
    is_dir: bool


@dataclass(frozen=True)
class _ShortcutSpec:
    name: str
    executable: str | None


@dataclass(frozen=True)
class _InstallContext:
    destination: Path
    provider: str
    owner: str
    repo: str
    tag: str


def _check_file_ext(path: str | Path, ext: str | list[str] | None) -> bool:
    if ext is None:
        return True
    if not isinstance(ext, list):
        ext = [ext]
    return any(Path(path).name.lower().endswith(item.lower()) for item in ext)


def _install_path(source: DownloadInfo | str | Path) -> Path:
    """Return the absolute source path, so install records never depend on the working directory."""
    path = source.path if isinstance(source, DownloadInfo) else Path(source)
    return path.expanduser().resolve(strict=False)


def _app_dir() -> Path:
    return config_app_dir(CONF)


def _bin_dir() -> Path:
    return config_bin_dir(CONF)


_path_segment = path_segment
_tag_path_segment = tag_dir_name
TRUSTED_LAYOUT_HINT = (
    "Install sources must follow APP_DIR/PROVIDER/OWNER/REPO/TAG/FILENAME; "
    "for other files use --untrusted --from PROVIDER/OWNER/REPO/TAG"
)


def _untrusted_context(
    provider: str | None, owner: str | None, repo: str | None, tag: str | None
) -> _InstallContext:
    if provider is None or owner is None or repo is None or tag is None:
        raise ValueError("provider, owner, repo, and tag are required for untrusted installs")
    registry = providers()
    if provider not in registry:
        raise ValueError(f"Unknown provider: {provider}. Known providers: {', '.join(sorted(registry))}")
    check_owner(registry[provider], owner)
    return _InstallContext(
        destination=release_dir(_app_dir(), provider, owner, repo, tag),
        provider=provider,
        owner=owner,
        repo=repo,
        tag=tag,
    )


def _install_context(
    source_path: Path,
    *,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> _InstallContext:
    if untrusted:
        return _untrusted_context(provider, owner, repo, tag)
    if provider is not None or owner is not None or repo is not None or tag is not None:
        raise ValueError("provider, owner, repo, and tag can only be used with untrusted installs")

    resolved_app_dir = _app_dir().resolve(strict=False)
    resolved_source = source_path.resolve(strict=False)
    if not resolved_source.is_relative_to(resolved_app_dir):
        raise ValueError(f"Cannot install a source outside APP_DIR: {source_path}. {TRUSTED_LAYOUT_HINT}")

    relative = resolved_source.relative_to(resolved_app_dir)
    if len(relative.parts) != 5 or relative.parts[0] not in providers():
        raise ValueError(f"{TRUSTED_LAYOUT_HINT}: {source_path}")
    provider_part, owner_part, repo_part, tag_part, _filename = relative.parts
    return _InstallContext(
        destination=resolved_source.parent,
        provider=provider_part,
        owner=owner_from_dir(owner_part),
        repo=repo_part,
        tag=tag_part,
    )


def _install_destination(
    source_path: Path,
    *,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> Path:
    return _install_context(
        source_path,
        untrusted=untrusted,
        provider=provider,
        owner=owner,
        repo=repo,
        tag=tag,
    ).destination


def _is_relative_to(path: Path, parent: Path) -> bool:
    return path.resolve(strict=False).is_relative_to(parent.resolve(strict=False))


def _windows_kind(path: Path) -> str:
    if platforms.is_windows_installer_name(path.name):
        return INSTALL_WINDOWS_INSTALLER
    return INSTALL_WINDOWS_EXECUTABLE


def _delete_source(path: Path, *, keep_source: bool) -> bool:
    if keep_source:
        return False
    path.unlink()
    log.debug("Removed source %s", path)
    return True


def _run_reported(command: list[str], reporter: ui.Reporter) -> tuple[int, int]:
    """Run ``command`` with stdin closed, passing each output line (stdout and stderr) to ``reporter``."""
    with ui.spinner(f"Running {_command_line([Path(command[0]).name, *command[1:]])}"):
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
        assert process.stdout is not None
        with process.stdout:
            for line in process.stdout:
                reporter.process_output(line.rstrip("\r\n"))
        return process.pid, process.wait()


def _run_process(command: list[str]) -> tuple[int, int]:
    """Run ``command`` with its stdout streamed to stderr, or to the reporter when one is installed.

    Progress stays visible, while gitnest's own stdout (for example ``--yaml``) stays parseable.
    """
    reporter = ui.current_reporter()
    if reporter is not None:
        return _run_reported(command, reporter)
    process = subprocess.Popen(command, stdout=STDERR_FD)
    return process.pid, process.wait()


def _run_process_output(command: list[str]) -> tuple[int, int, str]:
    """Run ``command`` and return its process ID, exit code, and output; the reporter also gets the lines."""
    reporter = ui.current_reporter()
    # Under a front end the child must not read the terminal; the CLI call stays as it was.
    closed_stdin: dict[str, Any] = {"stdin": subprocess.DEVNULL} if reporter is not None else {}
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        **closed_stdin,
    )
    stdout, stderr = process.communicate()
    output = f"{stdout or ''}{stderr or ''}"
    if reporter is not None:
        for line in output.splitlines():
            reporter.process_output(line)
    return process.pid, process.returncode, output


def _parse_pipx_name(output: str) -> str | None:
    """Return the pipx app (venv) name from ``pipx install`` output.

    pipx prints ``installed package NAME VERSION`` and, with ``--suffix``,
    ``installed package NAME VERSION (NAMESUFFIX)``; the app name is the one in parentheses.
    """
    match = re.search(r"installed package\s+([^\s,]+)\s+[^\s,]+(?:\s+\(([^)\s]+)\))?", output, flags=re.IGNORECASE)
    if match is None:
        return None
    return match.group(2) or match.group(1)


def _install_succeeded(info: InstallInfo) -> bool:
    if info.kind in {INSTALL_PYTHON_WHEEL, INSTALL_PIPX}:
        return info.exit_code == 0
    return True


def _download_verification(source: DownloadInfo | str | Path) -> Verification | None:
    """Return the verification a :class:`DownloadInfo` source carries from its download, else ``None``."""
    return source.verification if isinstance(source, DownloadInfo) else None


def _local_verification(
    path: Path,
    *,
    sha256: str | None,
    require_digest: bool | None,
    preset: Verification | None = None,
) -> Verification:
    """Verify a local install source before anything changes; return its outcome.

    ``sha256`` (``--sha256``) is the only expected digest of a local file and no request is
    made. Without it, ``preset`` (the verification of a file gitnest just downloaded) is used,
    else the file is ``unverified``. Directories (``.app`` bundles) are not hashed: they are
    ``unknown`` and refuse ``sha256`` and required verification. ``require_digest`` ``None``
    reads ``REQUIRE_DIGEST``. The file is never removed.

    :raises DigestMismatchError: when the file does not match ``sha256``; the file is kept.
    :raises DigestRequiredError: when verification is required and there is no digest.
    :raises ValueError: for a malformed ``sha256`` or a directory with a requested verification.
    """
    expected = ExpectedDigest(parse_sha256(sha256), SOURCE_USER) if sha256 is not None else None
    required = config_require_digest(CONF) if require_digest is None else require_digest
    if path.is_dir():
        if expected is not None or required:
            raise ValueError(
                f"{path.name} is a directory: SHA-256 verification needs a regular file, so --sha256 and "
                "required verification (--require-digest, REQUIRE_DIGEST) cannot apply to it. Install it "
                "without them, or set REQUIRE_DIGEST to false for this install."
            )
        return Verification.unknown()
    if not path.exists():
        return Verification.unknown()  # the install step reports the missing file
    if expected is None and preset is not None and preset.sha256 is not None:
        if required and not preset.verified:
            raise DigestRequiredError(path.name)
        return preset
    if expected is None and required:
        raise DigestRequiredError(path.name, "local files are verified only with --sha256")
    with ui.spinner(f"Verifying {path.name}"):
        actual = file_sha256(path)
    if expected is not None and actual != expected.sha256:
        error = DigestMismatchError(path.name, expected, actual)
        error.add_note(f"Nothing was installed; the file was kept: {path}")
        raise error
    verification = Verification.checked(actual, expected)
    log_verification(path.name, verification)
    return verification


def _record_successful_install(
    context: _InstallContext,
    info: InstallInfo,
    selection: SelectionInputs | None = None,
    origin: str | None = None,
) -> str | None:
    """Record a successful install and return its ID; failed process installs are not recorded."""
    if not _install_succeeded(info):
        return None
    install_id, installed_at = new_install_id(context.tag, info.source_path.name)
    metadata_file = context.destination.parents[3] / METADATA_FILENAME
    record_install(
        InstallMetadata(
            id=install_id,
            status="installed",
            provider=context.provider,
            owner=context.owner,
            repo=context.repo,
            tag=context.tag,
            installed_at=installed_at,
            source_path=info.source_path,
            destination=info.destination,
            kind=info.kind,
            extracted_paths=info.extracted_paths,
            executable_paths=info.executable_paths,
            link_paths=info.link_paths,
            shortcut_paths=info.shortcut_paths,
            pipx_name=info.pipx_name,
            pipx_suffix=info.pipx_suffix,
            venv=info.venv,
            keep_source=info.keep_source,
            source_removed=info.source_removed,
            notes=info.notes,
            process_id=info.process_id,
            exit_code=info.exit_code,
            success_verified=info.success_verified,
            verified=info.verified,
            programs=[{"name": item.name, "version": item.version} for item in info.programs]
            if info.verified
            else None,
            selection=selection.as_record() if selection is not None else None,
            package_name=info.package_name,
            package_version=info.package_version,
            package_manager=info.package_manager,
            origin=origin,
            icon_path=info.icon_path,
            icon_source=info.icon_source,
            startup_wm_class=info.startup_wm_class,
            categories=info.categories,
            **(info.verification or Verification.unknown()).as_record(),
        ),
        path=metadata_file,
    )
    return install_id


def _metadata_file() -> Path:
    return _app_dir() / METADATA_FILENAME


def _check_origin(origin: str | None) -> str | None:
    """Return ``origin`` unchanged, raising ``ValueError`` when it is empty or blank."""
    if origin is not None and not origin.strip():
        raise ValueError("The origin cannot be empty; pass a URL or a short description, or omit --origin")
    return origin


def _platform_problem(name: str, *, ignore_platform: bool) -> str | None:
    """Return why the file ``name`` must not be installed here, or ``None``.

    Uses :func:`platforms.platform_mismatch` against this machine; an undetectable
    host is not judged. ``ignore_platform`` skips the check (Wine, emulation).
    """
    if ignore_platform:
        return None
    try:
        host = platforms.detect_platform()
    except ValueError:
        return None
    reason = platforms.platform_mismatch(name, host)
    if reason is None:
        return None
    return (
        f"{name} is {reason}, not for this machine ({host}). Use gitnest download for files meant for "
        "other platforms, or pass --ignore-platform to install it anyway (for example under Wine or emulation)."
    )


UPDATABLE_KINDS = frozenset(
    {INSTALL_ARCHIVE, INSTALL_APPIMAGE, INSTALL_EXECUTABLE, INSTALL_WINDOWS_EXECUTABLE, INSTALL_PIPX}
)


def _check_update_kind(kind: str) -> None:
    """Raise for installed record kinds that :func:`update` cannot replace."""
    if kind in UPDATABLE_KINDS:
        return
    if kind == INSTALL_PYTHON_WHEEL:
        raise ValueError(
            "Wheels installed with --venv cannot be updated: install the new wheel with "
            "gitnest install --venv PATH, then remove the old record with gitnest uninstall --tag OLD_TAG."
        )
    raise ValueError(f"Unsupported installed record for update: {kind}")


SWITCHABLE_KINDS = frozenset({INSTALL_ARCHIVE, INSTALL_APPIMAGE, INSTALL_EXECUTABLE, INSTALL_WINDOWS_EXECUTABLE})
"""Kinds whose launchers gitnest creates, so several versions can stay installed and switch."""

SINGLE_FILE_KINDS = frozenset({INSTALL_APPIMAGE, INSTALL_EXECUTABLE, INSTALL_WINDOWS_EXECUTABLE})
"""Switchable kinds that install one file, which every launcher of the version runs."""

LinkSpec = tuple[str, str | None]
"""A launcher requested by name: ``(name, path)`` runs ``path`` inside the installed version
(a path with a separator is taken literally, a bare file name must match one file), and
``(name, None)`` runs the executable gitnest would offer for launchers whose file name is ``name``
(ignoring case, ``.AppImage``, and Windows executable suffixes such as ``.exe``), else the only
one offered."""

LaunchersChooser = Callable[[Path, Sequence[Path], str], Sequence[tuple[str, Path]]]
"""Picks launcher names for a version without launchers: ``(destination, executables, repo)``
to ``(name, executable)`` pairs. :func:`ask_launchers` asks on the terminal."""

_LINK_CHOOSER: ContextVar[LaunchersChooser | None] = ContextVar("gitnest_link_chooser", default=None)
"""The ``choose_links`` callback of the install running in this thread (see :func:`_install_local`)."""

_LINK_SHORTCUTS: ContextVar[bool] = ContextVar("gitnest_link_shortcuts", default=True)
"""While a ``choose_links`` callback runs: whether the chosen launchers get user-menu shortcuts.

False for bare executables, so a front end can say so and check names against the launcher directory only.
"""


def _is_switchable(record: InstallRecord) -> bool:
    return record.data.get("kind") in SWITCHABLE_KINDS


def _is_active(record: InstallRecord) -> bool:
    """Return whether the version owns launchers or shortcuts; only then is it in use."""
    return bool(_record_paths(record, "link_paths") or _record_paths(record, "shortcut_paths"))


def _repo_records(data: dict[str, Any], repo_key: str) -> list[InstallRecord]:
    return [record for record in installed_records(data) if record.repo_key == repo_key]


def _install_time(record: InstallRecord) -> datetime:
    try:
        moment = datetime.fromisoformat(str(record.data.get("installed_at")))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _install_order(records: Sequence[InstallRecord]) -> list[InstallRecord]:
    """Return ``records`` oldest first by install time; ties keep their order in the metadata file."""
    indexed = sorted(enumerate(records), key=lambda item: (_install_time(item[1]), item[0]))
    return [record for _index, record in indexed]


def _version_label(record: InstallRecord) -> str:
    return f"{record.repo_key} {record.tag}"


def _check_platform(name: str, *, ignore_platform: bool) -> None:
    problem = _platform_problem(name, ignore_platform=ignore_platform)
    if problem is not None:
        raise ValueError(problem)


def _record_paths(record: InstallRecord, key: str) -> tuple[Path, ...]:
    values = record.data.get(key, [])
    if values is None:
        return ()
    if not isinstance(values, list):
        raise ValueError(f"Invalid gitnest metadata path list: {key}")
    return tuple(Path(str(value)).expanduser() for value in values)


def _record_path(record: InstallRecord, key: str) -> Path | None:
    value = record.data.get(key)
    if value is None:
        return None
    return Path(str(value)).expanduser()


def _record_text(record: InstallRecord, key: str) -> str | None:
    value = record.data.get(key)
    return str(value) if value is not None else None


def _record_source_path(record: InstallRecord) -> Path | None:
    return _record_path(record, "source_path")


def _matching_uninstall_records(
    data: dict[str, Any],
    name: str,
    *,
    tag: str | None,
    install_id: str | None,
) -> list[InstallRecord]:
    repo_key = resolve_repo_key(data, name)
    records = [record for record in installed_records(data) if record.repo_key == repo_key]
    if tag is not None:
        records = [record for record in records if record.tag == tag]
    if install_id is not None:
        records = [record for record in records if record.id == install_id]
    if not records:
        selectors = []
        if tag is not None:
            selectors.append(f"tag={tag}")
        if install_id is not None:
            selectors.append(f"id={install_id}")
        suffix = f" ({', '.join(selectors)})" if selectors else ""
        raise ValueError(f"No install record matches: {name}{suffix}")
    return records


def _matching_update_records(
    data: dict[str, Any],
    repo_key: str,
    *,
    tag: str | None,
    install_id: str | None,
) -> list[InstallRecord]:
    records = [record for record in installed_records(data) if record.repo_key == repo_key]
    if tag is not None:
        records = [record for record in records if record.tag == tag]
    if install_id is not None:
        records = [record for record in records if record.id == install_id]
    if not records:
        selectors = []
        if tag is not None:
            selectors.append(f"tag={tag}")
        if install_id is not None:
            selectors.append(f"id={install_id}")
        suffix = f" ({', '.join(selectors)})" if selectors else ""
        raise ValueError(f"No install record matches: {repo_key}{suffix}")
    return records


def _record_choice(record: InstallRecord) -> str:
    source_path = _record_path(record, "source_path")
    source = f" source={source_path.name}" if source_path is not None else ""
    return f"{record.id} tag={record.tag}{source} destination={record.destination}"


def _selection_error(records: Sequence[InstallRecord]) -> ValueError:
    choices = "\n".join(f"{index}. {_record_choice(record)}" for index, record in enumerate(records, 1))
    return ValueError(f"Multiple install records match. Select with --tag or --id:\n{choices}")


def _carry_over_record(
    data: dict[str, Any],
    repo_key: str,
    *,
    tag: str | None,
    install_id: str | None,
) -> InstallRecord:
    """Return the version whose settings an update keeps: ``tag``/``install_id``, else active, else newest."""
    matches = _install_order(_matching_update_records(data, repo_key, tag=tag, install_id=install_id))
    if tag is not None or install_id is not None:
        if len(matches) > 1:
            raise _selection_error(matches)
        return matches[0]
    active = [record for record in matches if _is_active(record)]
    return (active or matches)[-1]


def _already_installed_error(record: InstallRecord) -> ValueError:
    message = f"Target tag is already installed: {record.tag}"
    if _is_switchable(record) and not _is_active(record):
        message += f". It is not active; run gitnest switch {record.repo_key} {record.tag} to use it."
    return ValueError(message)


def _remove_file_or_link(path: Path) -> tuple[Path | None, Path | None]:
    try:
        if path.is_dir() and not path.is_symlink():
            rmtree(path)
        else:
            path.unlink()
    except FileNotFoundError:
        log.debug("Already missing: %s", path)
        return None, path
    log.debug("Removed %s", path)
    return path, None


def _remove_paths(paths: Sequence[Path]) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    removed: list[Path] = []
    missing: list[Path] = []
    for path in paths:
        removed_path, missing_path = _remove_file_or_link(path)
        if removed_path is not None:
            removed.append(removed_path)
        if missing_path is not None:
            missing.append(missing_path)
    return tuple(removed), tuple(missing)


def _pipx_uninstall(pipx_name: str) -> tuple[int, int, str | None]:
    """Run ``pipx uninstall``; an app pipx no longer has counts as removed.

    Any other failure raises, so the caller keeps the install record and files.
    """
    try:
        with ui.spinner(f"Running pipx uninstall {pipx_name}"):
            process_id, exit_code, output = _run_process_output(
                [sys.executable, "-m", "pipx", "uninstall", pipx_name]
            )
    except OSError as exc:
        raise RuntimeError(f"pipx uninstall could not be started for {pipx_name}: {exc}") from exc
    output = output.strip()
    if exit_code != 0:
        if "nothing to uninstall" in output.lower():
            return process_id, exit_code, f"pipx app {pipx_name} was already uninstalled."
        detail = f": {output}" if output else ""
        raise RuntimeError(
            f"pipx uninstall {pipx_name} exited with code {exit_code}; nothing was removed{detail}"
        )
    return process_id, exit_code, output or None


def _venv_uninstall_note(record: InstallRecord) -> str:
    """Tell how to remove a wheel's package from its venv; gitnest leaves venv contents alone.

    The venv may have had the package (or depend on it) before gitnest installed the wheel.
    """
    source_path = _record_path(record, "source_path")
    try:
        package = str(parse_wheel_filename(source_path.name)[0]) if source_path is not None else None
    except InvalidWheelFilename:
        package = None
    package = package or "PACKAGE"
    venv = record.data.get("venv")
    if not isinstance(venv, str) or not venv:
        return (
            f"gitnest does not remove packages from virtual environments: {package} is still installed. "
            f"Remove it with VENV/bin/python -m pip uninstall {package}."
        )
    python = Path(venv) / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    return (
        f"gitnest does not remove packages from virtual environments: {package} is still installed in {venv}. "
        f"Remove it with {_command_line([str(python), '-m', 'pip', 'uninstall', package])}."
    )


def _should_remove_destination(record: InstallRecord, *, keep_source: bool) -> bool:
    if keep_source:
        return False
    if record.data.get("kind") == INSTALL_WINDOWS_INSTALLER:
        return False
    return True


def _safe_update_source(path: Path, *, pipx: bool) -> None:
    if pipx:
        if not _check_file_ext(path, PIPX_EXTENSIONS):
            raise ValueError(f"Unsupported pipx update source: {path.name}")
        return
    if _check_file_ext(path, [".tar", ".tgz", ".tar.gz", ".zip"]):
        return
    if _check_file_ext(path, [".appimage", ".AppImage"]):
        return
    if _check_file_ext(path, ".exe") and _windows_kind(path) == INSTALL_WINDOWS_EXECUTABLE:
        return
    if _is_bare_source(path):
        return
    raise ValueError(f"Unsupported update source: {path.name}")


def _infer_link_specs(record: InstallRecord) -> tuple[tuple[str, str], ...]:
    link_paths = _record_paths(record, "link_paths")
    executable_paths = _record_paths(record, "executable_paths")
    if not link_paths or len(link_paths) != len(executable_paths):
        return ()
    specs: list[tuple[str, str]] = []
    for link_path, executable_path in zip(link_paths, executable_paths, strict=True):
        try:
            executable = executable_path.relative_to(record.destination)
        except ValueError:
            return ()
        name = link_path.stem if link_path.suffix == ".cmd" else link_path.name
        specs.append((name, executable.as_posix()))
    return tuple(specs)


_ELF_MACHINES = {3: platforms.ARCH_X86, 40: platforms.ARCH_ARMV7, 62: platforms.ARCH_X86_64, 183: platforms.ARCH_ARM64}
_MACHO_CPU_TYPES = {
    7: platforms.ARCH_X86,
    0x01000007: platforms.ARCH_X86_64,
    12: platforms.ARCH_ARMV7,
    0x0100000C: platforms.ARCH_ARM64,
}
_ByteOrder = Literal["big", "little"]
_MACHO_THIN: dict[bytes, _ByteOrder] = {
    b"\xfe\xed\xfa\xce": "big",
    b"\xfe\xed\xfa\xcf": "big",
    b"\xce\xfa\xed\xfe": "little",
    b"\xcf\xfa\xed\xfe": "little",
}
_MACHO_FAT = {b"\xca\xfe\xba\xbe": 20, b"\xca\xfe\xba\xbf": 32}  # fat_arch entry sizes
_MACHO_MAX_SLICES = 20
"""Universal Mach-O files have few slices; Java class files put a version of 45 or more there."""
_NATIVE_HEADER_SIZE = 4096


@dataclass(frozen=True)
class _NativeFormat:
    """What the header of a file says: the OS whose program format it has, and its architectures.

    ``os`` is ``linux`` for ELF and ``macos`` for Mach-O, else ``None``; ``arches`` lists each
    slice's architecture (``unknown (N)`` for machine values gitnest does not know).
    """

    os: str | None
    arches: tuple[str, ...] = ()
    description: str = "an unrecognized file"


def _native_format(path: Path) -> _NativeFormat:
    """Read the header of ``path`` and tell an ELF or Mach-O program from any other file."""
    with path.open("rb") as file:
        header = file.read(_NATIVE_HEADER_SIZE)
    if header.startswith(b"\x7fELF") and len(header) >= 20:
        order: _ByteOrder = "big" if header[5] == 2 else "little"
        machine = int.from_bytes(header[18:20], order)
        arch = _ELF_MACHINES.get(machine, f"unknown ({machine})")
        return _NativeFormat(platforms.OS_LINUX, (arch,), f"an ELF (Linux) program for {arch}")
    magic = header[:4]
    if magic in _MACHO_THIN and len(header) >= 8:
        cpu = int.from_bytes(header[4:8], _MACHO_THIN[magic])
        arch = _MACHO_CPU_TYPES.get(cpu, f"unknown ({cpu:#x})")
        return _NativeFormat(platforms.OS_MACOS, (arch,), f"a Mach-O (macOS) program for {arch}")
    if magic in _MACHO_FAT and len(header) >= 8:
        count = int.from_bytes(header[4:8], "big")
        entry = _MACHO_FAT[magic]
        if 0 < count < _MACHO_MAX_SLICES and len(header) >= 8 + count * entry:
            arches = tuple(
                _MACHO_CPU_TYPES.get(cpu, f"unknown ({cpu:#x})")
                for index in range(count)
                for cpu in (int.from_bytes(header[8 + index * entry : 12 + index * entry], "big"),)
            )
            return _NativeFormat(
                platforms.OS_MACOS, arches, f"a universal Mach-O (macOS) program for {', '.join(arches)}"
            )
    if not header:
        return _NativeFormat(None, description="an empty file")
    if header.startswith(b"#!"):
        first = header.splitlines()[0].decode(errors="replace")
        return _NativeFormat(None, description=f"a script ({first[:60]})")
    if b"\0" not in header:
        return _NativeFormat(None, description="a text file")
    return _NativeFormat(None)


def _check_native_program(path: Path, *, ignore_platform: bool) -> None:
    """Raise unless ``path`` is a native program this machine runs (see :func:`install_executable`)."""
    host_os = platforms.host_os()
    found = _native_format(path)
    expected = {platforms.OS_LINUX: "a Linux", platforms.OS_MACOS: "a macOS"}.get(host_os or "", "a native")
    if found.os is None or (host_os is not None and found.os != host_os):
        raise ValueError(f"{path.name} is not {expected} program: it is {found.description}.")
    if ignore_platform:
        return
    try:
        host = platforms.detect_platform()
    except ValueError:
        return
    if not any(platforms.runs_arch(host, arch) for arch in found.arches):
        raise ValueError(
            f"{path.name} is {found.description}, not for this machine ({host}). Use gitnest download for "
            "files meant for other platforms, or pass --ignore-platform to install it anyway."
        )


def _is_bare_source(path: Path) -> bool:
    """Return whether the local file ``path`` installs as a bare executable here (never on Windows)."""
    return not _is_windows_host() and platforms.is_bare_name(path.name) and path.is_file()


def _list_item_kind(path: Path) -> str:
    if path.is_dir():
        if _check_file_ext(path, ".app"):
            return INSTALL_APP_BUNDLE
        return "directory"
    if _check_file_ext(path, [".tar", ".tgz", ".tar.gz", ".zip"]):
        return INSTALL_ARCHIVE
    if _check_file_ext(path, [".appimage", ".AppImage"]):
        return INSTALL_APPIMAGE
    if _check_file_ext(path, [".exe", ".msi"]):
        return _windows_kind(path)
    if _check_file_ext(path, ".whl"):
        return INSTALL_PYTHON_WHEEL
    if platforms.is_bare_name(path.name):
        try:
            if _native_format(path).os is not None:
                return INSTALL_EXECUTABLE
        except OSError:
            pass
    return "file"


def _tag_content_counts(tag_path: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    try:
        children = sorted(tag_path.iterdir(), key=lambda child: child.name.lower())
    except FileNotFoundError:
        return counts
    for child in children:
        if child.name.endswith(PARTIAL_SUFFIX) and child.is_file():
            continue  # an interrupted download, never a usable item
        if child.name.startswith(f"{ICON_COPY_STEM}.") and child.is_file():
            continue  # gitnest's copy of a shortcut icon, part of an installed version
        kind = _list_item_kind(child)
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def _downloaded_tag_kind(counts: dict[str, int]) -> str:
    if not counts:
        return "directory"
    if len(counts) == 1:
        return next(iter(counts))
    return "mixed"


_ListGroups = dict[str, dict[str, dict[str, dict[str, dict[str, Any]]]]]


def _add_list_item(
    groups: _ListGroups,
    *,
    provider: str,
    owner: str,
    repo: str,
    tag: str,
    tag_path: Path | None,
    item: ListItemInfo,
) -> None:
    owner_group = groups.setdefault(provider, {}).setdefault(owner, {})
    repo_group = owner_group.setdefault(repo, {})
    tag_group = repo_group.setdefault(tag, {"path": tag_path, "items": []})
    if tag_group["path"] is None and tag_path is not None:
        tag_group["path"] = tag_path
    tag_group["items"].append(item)


def _visible_dirs(path: Path) -> list[Path]:
    return sorted(
        (child for child in path.iterdir() if child.is_dir() and not child.name.startswith(".")),
        key=lambda child: child.name.lower(),
    )


def _scan_downloads(groups: _ListGroups, app_dir: Path) -> None:
    """Add one item per tag directory under known provider directories; ignore everything else."""
    for provider in sorted(providers()):
        provider_path = app_dir.joinpath(provider)
        if not provider_path.is_dir():
            continue
        for owner_path in _visible_dirs(provider_path):
            for repo_path in _visible_dirs(owner_path):
                for tag_path in _visible_dirs(repo_path):
                    counts = _tag_content_counts(tag_path)
                    _add_list_item(
                        groups,
                        provider=provider,
                        owner=owner_from_dir(owner_path.name),
                        repo=repo_path.name,
                        tag=tag_path.name,
                        tag_path=tag_path,
                        item=ListItemInfo(
                            name=tag_path.name,
                            kind=_downloaded_tag_kind(counts),
                            path=tag_path,
                            content_counts=counts,
                        ),
                    )


def _scan_installs(groups: _ListGroups, data: dict[str, Any]) -> None:
    for record in installed_records(data):
        source_path = _record_path(record, "source_path")
        _add_list_item(
            groups,
            provider=record.provider,
            owner=record.owner,
            repo=record.repo,
            tag=record.tag,
            tag_path=record.destination,
            item=ListItemInfo(
                name=record.tag,
                kind=str(record.data.get("kind") or "file"),
                path=record.destination,
                installed=True,
                missing=not record.destination.exists(),
                install_id=record.id,
                source_path=source_path,
                destination=record.destination,
                selection=record.data.get("selection") if isinstance(record.data.get("selection"), dict) else None,
                package_name=_record_text(record, "package_name"),
                package_version=_record_text(record, "package_version"),
                package_manager=_record_text(record, "package_manager"),
                origin=_record_text(record, "origin"),
                active=_is_active(record),
                verified=_record_verified(record),
                programs=_record_programs(record),
                verification=Verification.from_record(record.data),
            ),
        )


def _record_verified(record: InstallRecord) -> bool | None:
    value = record.data.get("verified")
    return value if isinstance(value, bool) else None


def _record_programs(record: InstallRecord) -> tuple[InstalledProgram, ...]:
    programs = record.data.get("programs")
    if not isinstance(programs, list):
        return ()
    return tuple(
        InstalledProgram(str(item["name"]), str(item["version"]) if item.get("version") is not None else None)
        for item in programs
        if isinstance(item, dict) and item.get("name")
    )


def _interrupted_switch_notes(data: dict[str, Any]) -> tuple[str, ...]:
    """Warn about launchers that run another installed version than the one whose record lists them.

    That is what a switch interrupted before saving its records leaves; rerunning it completes it.
    """
    notes: list[str] = []
    records = installed_records(data)
    for repo_key in dict.fromkeys(record.repo_key for record in records):
        versions = [record for record in records if record.repo_key == repo_key]
        targets: dict[str, InstallRecord] = {}
        for record in versions:
            for path in (*_record_paths(record, "link_paths"), *_record_paths(record, "shortcut_paths")):
                if not _path_taken(path) or _launcher_owned(path, record.destination):
                    continue
                owner = next((other for other in versions if _launcher_owned(path, other.destination)), None)
                if owner is not None:
                    targets.setdefault(owner.id, owner)
        for owner in targets.values():
            notes.append(
                f"Launchers of {repo_key} run {owner.tag} but are recorded for another version, as an "
                f"interrupted switch leaves them. Run gitnest switch {repo_key} {owner.tag} to complete it."
            )
    return tuple(notes)


def _list_info_from_groups(app_dir: Path, installed_only: bool, groups: _ListGroups) -> AppListInfo:
    provider_infos: list[ProviderListInfo] = []
    for provider_name, provider_group in sorted(groups.items()):
        owners: list[OwnerListInfo] = []
        for owner_name, owner_group in sorted(provider_group.items()):
            repos: list[RepoListInfo] = []
            for repo_name, repo_group in sorted(owner_group.items()):
                tags = [
                    TagListInfo(name=tag_name, path=tag_group["path"], items=tuple(tag_group["items"]))
                    for tag_name, tag_group in sorted(repo_group.items())
                    if tag_group["items"]
                ]
                if tags:
                    repos.append(RepoListInfo(owner=owner_name, name=repo_name, tags=tuple(tags)))
            if repos:
                owners.append(OwnerListInfo(name=owner_name, repos=tuple(repos)))
        if owners:
            provider_infos.append(ProviderListInfo(name=provider_name, owners=tuple(owners)))
    return AppListInfo(app_dir=app_dir, installed_only=installed_only, providers=tuple(provider_infos))


def list_apps(*, installed: bool = False) -> AppListInfo:
    """List downloaded and installed apps grouped by provider, owner, repository, and tag.

    Downloads come from ``APP_DIR/PROVIDER/OWNER/REPO/TAG`` directories of known
    providers; other directories (``bin``, dot entries, unrelated software) are
    ignored. With ``installed=True`` only install records are listed, including
    records whose destination is missing.

    Installed items report ``active`` for versions that own launchers. ``notes`` warns when
    launchers run another installed version than the one whose record lists them (an
    interrupted switch) and names the :func:`switch` call that completes it.
    """
    app_dir = _app_dir()
    groups: _ListGroups = {}
    if not installed:
        _scan_downloads(groups, app_dir)
    data = load_metadata(_metadata_file())
    _scan_installs(groups, data)
    info = _list_info_from_groups(app_dir, installed, groups)
    return replace(info, notes=_interrupted_switch_notes(data))


def _tree_size(path: Path) -> int:
    """Return the bytes of the regular files in ``path`` (a file or directory), without following links."""
    if not path.is_dir() or path.is_symlink():
        return path.lstat().st_size if path.is_file() and not path.is_symlink() else 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            child = Path(root, name)
            if child.is_file() and not child.is_symlink():
                total += child.lstat().st_size
    return total


def _resolved(path: Path) -> Path:
    return path.resolve(strict=False)


def _used_destinations(data: dict[str, Any]) -> set[Path]:
    return {_resolved(record.destination) for record in installed_records(data)}


def _downloaded_repos(app_dir: Path) -> dict[str, Path]:
    """Map the ``provider/owner/repo`` key of every repository directory under known providers to it."""
    repos: dict[str, Path] = {}
    for provider in sorted(providers()):
        provider_path = app_dir.joinpath(provider)
        if not provider_path.is_dir():
            continue
        for owner_path in _visible_dirs(provider_path):
            for repo_path in _visible_dirs(owner_path):
                repos[make_repo_key(provider, owner_from_dir(owner_path.name), repo_path.name)] = repo_path
    return repos


def _partial_downloads(directory: Path) -> list[Path]:
    return sorted(path for path in directory.rglob(f"*{PARTIAL_SUFFIX}") if path.is_file() and not path.is_symlink())


def plan_clean(name: str | None = None, *, tag: str | None = None) -> CleanInfo:
    """Return what :func:`clean_downloads` would delete, as a dry-run :class:`CleanInfo`, changing nothing.

    Unused downloads are tag directories ``APP_DIR/PROVIDER/OWNER/REPO/TAG`` of known providers
    that no install record uses as its destination (active and inactive installed versions are
    always kept, with everything inside them), plus partial downloads (``*.part``) inside directories
    that records use. Directories outside the provider layout are ignored.

    ``name`` limits the plan to one repository: a ``provider/owner/repo`` key or any trailing part
    of whole segments, matched against downloaded and installed repositories. ``tag`` limits it to
    that tag directory and needs ``name``.

    :raises ValueError: for ``tag`` without ``name``, or a ``name`` that matches no repository or
        several.
    """
    if tag is not None and name is None:
        raise ValueError("--tag needs NAME: gitnest clean NAME --tag TAG")
    app_dir = _app_dir()
    data = load_metadata(_metadata_file())
    repos = _downloaded_repos(app_dir)
    if name is not None:
        known = [*repos, *(record.repo_key for record in installed_records(data))]
        repo_key = match_repo_key(known, name, kind="downloaded or installed repo")
        repos = {repo_key: repos[repo_key]} if repo_key in repos else {}
    used = _used_destinations(data)
    paths: list[CleanPath] = []
    for repo_path in repos.values():
        for tag_path in _visible_dirs(repo_path):
            if tag is not None and tag_path.name != _tag_path_segment(tag):
                continue
            if _resolved(tag_path) not in used:
                paths.append(CleanPath(tag_path, _tree_size(tag_path)))
                continue
            paths.extend(CleanPath(path, _tree_size(path)) for path in _partial_downloads(tag_path))
    notes = () if paths else ("Nothing to clean.",)
    return CleanInfo(dry_run=True, paths=tuple(paths), notes=notes)


def _prune_empty_parents(tag_path: Path, app_dir: Path) -> None:
    """Remove the repository, owner, and provider directories of ``tag_path`` while they are empty."""
    stop = _resolved(app_dir)
    for parent in (tag_path.parent, tag_path.parent.parent, tag_path.parent.parent.parent):
        if _resolved(parent) == stop or not parent.is_dir() or any(parent.iterdir()):
            return
        parent.rmdir()
        log.debug("Removed empty directory %s", parent)


def clean_downloads(
    name: str | None = None,
    *,
    tag: str | None = None,
    dry_run: bool = False,
    yes: bool = False,
) -> CleanInfo:
    """Delete downloads no installed version uses, as planned by :func:`plan_clean`.

    ``name`` and ``tag`` scope the cleaning as in :func:`plan_clean`. With ``dry_run`` the plan is
    returned and nothing changes. Otherwise deleting needs ``yes=True`` (callers list the plan and
    ask first); without it ``ValueError`` is raised before anything is deleted. An empty plan
    succeeds either way with a "Nothing to clean." note.

    Each planned path is checked again right before deletion: a tag directory that an install
    record started using meanwhile is kept and named in ``notes``. Repository, owner, and provider
    directories left empty are removed; ``installs.yaml`` is never changed. Do not run it while a
    download is in progress: its partial file would be deleted and that download fails.
    """
    plan = plan_clean(name, tag=tag)
    if dry_run or not plan.paths:
        return plan
    if not yes:
        raise ValueError(
            f"gitnest clean would delete {len(plan.paths)} path(s). Pass -y/--yes to delete them, "
            "or --dry-run to list them."
        )
    app_dir = _app_dir()
    used = _used_destinations(load_metadata(_metadata_file()))
    deleted: list[CleanPath] = []
    notes: list[str] = []
    with ui.spinner("Removing unused downloads"):
        for item in plan.paths:
            path = item.path
            if not (path.exists() or path.is_symlink()):
                continue
            if path.is_dir() and _resolved(path) in used:
                notes.append(f"Kept {path}: an installed version uses it now.")
                continue
            removed, _missing = _remove_paths((path,))
            if not removed:
                continue
            deleted.append(item)
            if not path.name.endswith(PARTIAL_SUFFIX):
                _prune_empty_parents(path, app_dir)
    return CleanInfo(
        dry_run=False,
        paths=tuple(deleted),
        freed=sum(item.size for item in deleted),
        notes=tuple(notes),
    )


def _registry_string(key: Any, name: str, registry: Any) -> str | None:
    try:
        value, _value_type = registry.QueryValueEx(key, name)
    except OSError:
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"


def _installed_programs() -> tuple[InstalledProgram, ...]:
    """Return the programs Windows lists as installed, per user and per machine, in both registry views.

    Reads ``DisplayName`` and ``DisplayVersion`` of every uninstall entry under ``HKCU`` and
    ``HKLM``, in the 64-bit and 32-bit views; entries without a name are skipped and duplicates
    dropped. Returns nothing outside Windows.
    """
    if sys.platform != "win32":
        return ()
    import winreg

    programs: dict[tuple[str, str | None], InstalledProgram] = {}
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                root_key = winreg.OpenKey(root, _UNINSTALL_KEY, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            with root_key:
                try:
                    subkey_count = winreg.QueryInfoKey(root_key)[0]
                except OSError:
                    continue
                for index in range(subkey_count):
                    try:
                        app_key = winreg.OpenKey(root_key, winreg.EnumKey(root_key, index), 0, winreg.KEY_READ | view)
                    except OSError:
                        continue
                    with app_key:
                        name = _registry_string(app_key, "DisplayName", winreg)
                        version = _registry_string(app_key, "DisplayVersion", winreg)
                    if name is not None:
                        programs.setdefault((name, version), InstalledProgram(name, version))
    return tuple(programs.values())


def _venv_python(venv: str | Path | None) -> Path:
    if venv is None:
        raise ValueError("--venv is required when installing Python wheel files")
    venv_path = Path(venv).expanduser()
    if not venv_path.is_dir() or not (venv_path / "pyvenv.cfg").is_file():
        raise ValueError(f"Virtual environment root must contain pyvenv.cfg: {venv_path}")
    if sys.platform == "win32":
        python = venv_path / "Scripts" / "python.exe"
    else:
        python = venv_path / "bin" / "python"
    if not python.is_file():
        raise ValueError(f"Virtual environment Python executable does not exist: {python}")
    return python


def _is_archive_path(path: Path) -> bool:
    return _check_file_ext(path, [".tar", ".tgz", ".tar.gz", ".zip"])


def _pipx_command(source_path: Path, suffix: str | None) -> list[str]:
    command = [sys.executable, "-m", "pipx", "install"]
    if suffix is not None:
        command.extend(["--suffix", _path_segment(suffix, "suffix")])
    command.append(str(source_path))
    return command


def _safe_member_path(name: str) -> PurePosixPath:
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute():
        raise ValueError(f"Unsafe archive member path: {name}")
    parts = path.parts
    if not parts or any(part in {"", ".", ".."} or part.endswith(":") for part in parts):
        raise ValueError(f"Unsafe archive member path: {name}")
    return path


def _strip_root(members: Iterable[_ArchiveMember]) -> dict[str, PurePosixPath | None]:
    members = tuple(members)
    roots = {member.path.parts[0] for member in members}
    has_nested = any(len(member.path.parts) > 1 for member in members)
    can_strip = len(roots) == 1 and has_nested and all(
        len(member.path.parts) > 1 or member.is_dir for member in members
    )

    stripped: dict[str, PurePosixPath | None] = {}
    for member in members:
        parts = member.path.parts[1:] if can_strip else member.path.parts
        stripped[member.name] = PurePosixPath(*parts) if parts else None
    return stripped


def _target_path(destination: Path, relative: PurePosixPath) -> Path:
    target = destination.joinpath(*relative.parts)
    destination_resolved = destination.resolve(strict=False)
    target_resolved = target.resolve(strict=False)
    if not target_resolved.is_relative_to(destination_resolved):
        raise ValueError(f"Unsafe extraction target: {target}")
    return target


def _preflight_targets(destination: Path, members: Iterable[_ArchiveMember]) -> dict[str, Path]:
    stripped = _strip_root(members)
    targets: dict[str, Path] = {}
    seen: set[Path] = set()
    for name, relative in stripped.items():
        if relative is None:
            continue
        target = _target_path(destination, relative)
        if target in seen or target.exists():
            raise _install_target_exists(target)
        seen.add(target)
        targets[name] = target
    return targets


def _has_shebang(path: Path) -> bool:
    try:
        with path.open("rb") as file_obj:
            return file_obj.read(2) == b"#!"
    except OSError:
        return False


def _is_executable_candidate(path: Path) -> bool:
    if not path.is_file():
        return False
    if path.suffix.lower() in WINDOWS_EXECUTABLE_SUFFIXES or path.name.lower().endswith(".appimage"):
        return True
    return os.access(path, os.X_OK) or _has_shebang(path)


def _detect_executables(paths: Iterable[Path]) -> tuple[Path, ...]:
    return tuple(path for path in paths if _is_executable_candidate(path))


def _resolve_executable(destination: Path, spec: str) -> Path:
    if "/" in spec or "\\" in spec:
        relative = _safe_member_path(spec)
        target = _target_path(destination, relative)
        if not target.is_file():
            raise ValueError(f"Executable does not exist: {spec}")
        return target

    matches = sorted(path for path in destination.rglob(spec) if path.is_file())
    if not matches:
        raise ValueError(f"Executable does not exist: {spec}")
    if len(matches) > 1:
        raise ValueError(f"Multiple executables match {spec}: {', '.join(str(path) for path in matches)}")
    return matches[0]


def _link_spec(link: LinkSpec) -> _ShortcutSpec:
    name, executable = link
    if not name or executable == "":
        raise ValueError("Link must be NAME or NAME:PATH with a non-empty name and path")
    return _ShortcutSpec(name=_path_segment(name, "name"), executable=executable)


def _launcher_stem(path: Path) -> str:
    """``path``'s file name without an ``.AppImage`` or Windows executable suffix, case-folded."""
    name = path.name.casefold()
    if name.endswith(".appimage"):
        return name[: -len(".appimage")]
    if path.suffix.lower() in WINDOWS_EXECUTABLE_SUFFIXES:
        return name[: -len(path.suffix)]
    return name


def _display_candidate(destination: Path, candidate: Path) -> str:
    try:
        return candidate.relative_to(destination).as_posix()
    except ValueError:
        return candidate.as_posix()


def _resolve_named_link(destination: Path, name: str, candidates: Sequence[Path]) -> Path:
    """Pick the executable of a name-only link: the one named ``name``, else the only candidate."""
    wanted = name.casefold()
    matches = [candidate for candidate in candidates if _launcher_stem(candidate) == wanted]
    if len(matches) == 1:
        return matches[0]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError(
            f"Cannot pick an executable for launcher {name!r}: no executable was detected in {destination}. "
            "Use --link NAME:PATH to name one."
        )
    listed = ", ".join(sorted(_display_candidate(destination, candidate) for candidate in candidates))
    problem = f"several executables are named {name}" if matches else f"no executable is named {name}"
    raise ValueError(
        f"Cannot pick an executable for launcher {name!r}: {problem} among those detected in {destination}: "
        f"{listed}. Use --link NAME:PATH to name one."
    )


def _resolve_links(
    destination: Path,
    links: Sequence[LinkSpec],
    candidates: Sequence[Path],
) -> tuple[tuple[str, Path], ...]:
    """Resolve ``links`` inside ``destination``; name-only links pick among ``candidates``."""
    resolved: list[tuple[str, Path]] = []
    for link in links:
        spec = _link_spec(link)
        if spec.executable is None:
            resolved.append((spec.name, _resolve_named_link(destination, spec.name, candidates)))
        else:
            resolved.append((spec.name, _resolve_executable(destination, spec.executable)))
    return tuple(resolved)


def _parse_selection(selection: str, candidates: Sequence[Path]) -> tuple[Path, ...]:
    values = selection.replace(",", " ").split()
    selected: list[Path] = []
    for value in values:
        try:
            index = int(value)
        except ValueError as exc:
            raise ValueError(f"Invalid executable selection: {value}") from exc
        if index < 1 or index > len(candidates):
            raise ValueError(f"Executable selection out of range: {index}")
        selected.append(candidates[index - 1])
    return tuple(selected)


def _select_links(
    destination: Path,
    candidates: Sequence[Path],
    *,
    repo: str,
    links: Sequence[LinkSpec] | None,
    no_links: bool,
    shortcuts: bool = True,
) -> tuple[tuple[str, Path], ...]:
    if links is not None:
        return _resolve_links(destination, links, candidates)
    if no_links or not candidates:
        return ()
    chooser = _LINK_CHOOSER.get()
    if chooser is not None:
        # A front end asks instead of the terminal; its names are checked like --link names.
        token = _LINK_SHORTCUTS.set(shortcuts)
        try:
            chosen = chooser(destination, candidates, repo)
        finally:
            _LINK_SHORTCUTS.reset(token)
        return tuple((_path_segment(name, "launcher name"), Path(executable)) for name, executable in chosen)
    if not sys.stdin.isatty():
        return ()

    where = f"launchers in {_bin_dir()} and user-menu shortcuts" if shortcuts else f"launchers in {_bin_dir()}"
    selection = ui.choose(
        f"Select executables for {where} (Enter for none):",
        [str(candidate.relative_to(destination)) for candidate in candidates],
    )
    if not selection:
        return ()
    selected = _parse_selection(selection, candidates)
    names: list[str] = []
    for proposal, target in zip(_launcher_names(repo, selected), selected, strict=True):
        names.append(
            ui.ask(
                f"Launcher name for {target.relative_to(destination)}",
                proposal,
                validate=lambda name: _launcher_name_problem(name, names, shortcuts=shortcuts),
            )
        )
    return tuple(zip(names, selected, strict=True))


def _launcher_name_problem(name: str, chosen: Sequence[str], *, shortcuts: bool = True) -> str | None:
    """Return why ``name`` cannot name a new launcher, or ``None`` when it can.

    ``shortcuts`` is false for kinds without user-menu shortcuts, whose names only need a free launcher path.
    """
    try:
        _path_segment(name, "launcher name")
    except ValueError:
        return f"{name!r} is not a valid launcher name: use one file name without path separators."
    if name in chosen:
        return f"Launcher name {name} is already chosen for another executable."
    for path in _launcher_targets((name,), shortcuts=shortcuts):
        if _path_taken(path):
            return f"Launcher name {name} is taken: {path} already exists."
    return None


def _make_executable(path: Path) -> None:
    if sys.platform != "win32":
        path.chmod(path.stat().st_mode | 0o111)


def _copy_stream(source: IO[bytes], target: Path, advance: Callable[[int], None]) -> None:
    """Write ``source`` to the new file ``target`` in chunks, reporting each chunk to ``advance``."""
    with target.open("xb") as file:
        while chunk := source.read(EXTRACT_CHUNK_SIZE):
            file.write(chunk)
            advance(len(chunk))


def _copy_exec_bits(path: Path, member_mode: int) -> None:
    """Give an extracted file the execute bits its archive member had; other mode bits stay default."""
    if member_mode & 0o111 and sys.platform != "win32":
        path.chmod(path.stat().st_mode | (member_mode & 0o111))


def _launcher_names(base_name: str, selected: Sequence[Path]) -> tuple[str, ...]:
    base = _path_segment(base_name, "name")
    if len(selected) == 1:
        return (base,)

    names: list[str] = []
    counts: dict[str, int] = {}
    for path in selected:
        stem = _path_segment(path.stem or path.name, "name")
        name = f"{base}-{stem}"
        counts[name] = counts.get(name, 0) + 1
        if counts[name] > 1:
            name = f"{name}-{counts[name]}"
        names.append(name)
    return tuple(names)


def _command_text(target: Path, *, windows: bool) -> str:
    if windows:
        return f'@echo off\r\n"{target}" %*\r\n'
    return f'#!/bin/sh\nexec "{target}" "$@"\n'


def _write_command(path: Path, target: Path, *, windows: bool) -> None:
    if path.exists():
        raise _launcher_conflict(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_command_text(target, windows=windows))
    if not windows:
        path.chmod(path.stat().st_mode | 0o111)


def _launcher_path(name: str) -> Path:
    bin_dir = _bin_dir()
    return bin_dir / f"{name}.cmd" if sys.platform == "win32" else bin_dir / name


def _create_bin_link(name: str, target: Path) -> Path:
    link = _launcher_path(name)
    link.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        _write_command(link, target, windows=True)
        return link

    if link.exists() or link.is_symlink():
        raise _launcher_conflict(link)
    link.symlink_to(target)
    return link


def _shortcut_path(name: str) -> Path:
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "gitnest" / f"{name}.cmd"
    if sys.platform == "darwin":
        return Path.home() / "Applications" / f"{name}.command"
    return Path.home() / ".local" / "share" / "applications" / f"gitnest-{name}.desktop"


def _desktop_exec_value(path: Path | str) -> str:
    """Return ``path`` as a quoted Desktop Entry ``Exec`` argument.

    Quoting escapes ``"``, `` ` ``, ``$``, and ``\\``; the string-value rule then doubles every
    backslash, and ``%`` becomes ``%%`` so it is not read as a field code.
    """
    text = str(path)
    for char in ("\\", '"', "`", "$"):
        text = text.replace(char, f"\\{char}")
    text = text.replace("\\", "\\\\").replace("%", "%%")
    return f'"{text}"'


def _desktop_string_value(text: str | Path) -> str:
    """Return ``text`` as a Desktop Entry string value: backslashes and control characters escaped.

    Unlike ``Exec``, other keys take no quotes and no field codes, so ``%`` and spaces stay as they are.
    """
    escapes = {"\\": "\\\\", "\n": "\\n", "\t": "\\t", "\r": "\\r"}
    return "".join(escapes.get(char, char) for char in str(text))


def _desktop_list_value(text: str) -> str:
    """Return a ``;``-separated Desktop Entry list value, ending with ``;`` as the specification asks."""
    value = _desktop_string_value(text.strip())
    return value if value.endswith(";") else f"{value};"


def _desktop_entries() -> bool:
    """Return whether user-menu shortcuts are desktop entries here (Linux and other freedesktop systems)."""
    return sys.platform not in {"win32", "darwin"}


def _shortcut_text(name: str, target: Path, metadata: ShortcutMetadata | None = None) -> tuple[str, bool]:
    """Return the user-menu shortcut content for this platform and whether it must be executable.

    On Linux the desktop entry also carries ``metadata``: ``Icon=`` with the icon's absolute path,
    ``StartupWMClass=``, and ``Categories=`` (``Utility;`` when the app names none). Windows and
    macOS shortcuts are command files that cannot carry them.
    """
    if sys.platform == "win32":
        return _command_text(target, windows=True), False
    if sys.platform == "darwin":
        return _command_text(target, windows=False), True
    metadata = metadata or ShortcutMetadata()
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        f"Name={name}",
        f"Exec={_desktop_exec_value(target)}",
    ]
    if metadata.icon_path is not None:
        lines.append(f"Icon={_desktop_string_value(metadata.icon_path)}")
    lines.append("Terminal=false")
    if metadata.startup_wm_class:
        lines.append(f"StartupWMClass={_desktop_string_value(metadata.startup_wm_class)}")
    lines.append(f"Categories={_desktop_list_value(metadata.categories or DEFAULT_CATEGORIES)}")
    return "\n".join(lines) + "\n", False


def _create_shortcut(name: str, target: Path, metadata: ShortcutMetadata | None = None) -> Path:
    shortcut = _shortcut_path(name)
    if shortcut.exists() or shortcut.is_symlink():
        raise _launcher_conflict(shortcut)
    shortcut.parent.mkdir(parents=True, exist_ok=True)
    text, executable = _shortcut_text(name, target, metadata)
    shortcut.write_text(text)
    if executable:
        shortcut.chmod(shortcut.stat().st_mode | 0o111)
    return shortcut


def _switch_temporary(path: Path) -> Path:
    temporary = path.with_name(f".{path.name}.gitnest-switch")
    if temporary.is_symlink() or temporary.exists():
        temporary.unlink()
    return temporary


def _replace_text(path: Path, text: str, *, executable: bool) -> None:
    """Write ``path`` through a temporary sibling and ``os.replace``, so readers never see half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = _switch_temporary(path)
    temporary.write_text(text)
    if executable:
        temporary.chmod(temporary.stat().st_mode | 0o111)
    os.replace(temporary, path)


def _replace_symlink(path: Path, target: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = _switch_temporary(path)
    temporary.symlink_to(target)
    os.replace(temporary, path)


def _point_launcher(
    name: str, target: Path, metadata: ShortcutMetadata | None = None, *, shortcut: bool = True
) -> tuple[Path, Path | None]:
    """Create or atomically retarget the launcher ``name``, and its shortcut when ``shortcut``, to run ``target``.

    The shortcut is rewritten with ``metadata`` (the target version's icon and window class).
    """
    link = _launcher_path(name)
    if sys.platform == "win32":
        _replace_text(link, _command_text(target, windows=True), executable=False)
    else:
        _replace_symlink(link, target)
    if not shortcut:
        return link, None
    shortcut_path = _shortcut_path(name)
    text, executable = _shortcut_text(name, target, metadata)
    _replace_text(shortcut_path, text, executable=executable)
    return link, shortcut_path


def _path_taken(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _install_target_exists(path: Path) -> FileExistsError:
    return FileExistsError(
        f"Install target already exists: {path}. This tag may already be installed (see gitnest list "
        "--installed): uninstall it or remove the file, then retry."
    )


def _launcher_conflict(path: Path) -> FileExistsError:
    return FileExistsError(
        f"Launcher path already exists: {path}. Use --link NAME:PATH to choose another name, "
        "or --no-links to skip launchers."
    )


def _creates_shortcuts(kind: object) -> bool:
    """Return whether launchers of an install ``kind`` come with user-menu shortcuts.

    Bare executables are command-line programs, so they get launchers only.
    """
    return kind != INSTALL_EXECUTABLE


def _launcher_targets(names: Iterable[str], *, shortcuts: bool = True) -> tuple[Path, ...]:
    """Return every launcher path, and shortcut path when ``shortcuts``, that the launcher names would create."""
    return tuple(
        path
        for name in names
        for path in ((_launcher_path(name), _shortcut_path(name)) if shortcuts else (_launcher_path(name),))
    )


def _check_launcher_paths(paths: Sequence[Path], *, owned: Callable[[Path], bool] | None = None) -> None:
    """Raise before creating anything when a launcher or shortcut path is taken or repeated.

    ``owned`` marks existing paths that may be replaced, such as launchers of the install being updated.
    """
    seen: set[Path] = set()
    for path in paths:
        if path in seen or (_path_taken(path) and not (owned is not None and owned(path))):
            raise _launcher_conflict(path)
        seen.add(path)


def _launcher_owned(path: Path, destination: Path) -> bool:
    """Return whether ``path`` is a gitnest launcher or shortcut for files in ``destination``.

    Symlinks must point inside ``destination``; regular files (wrappers and shortcuts) must name a
    file inside it.
    """
    roots = {destination, destination.resolve(strict=False)}
    if path.is_symlink():
        target = Path(os.path.abspath(path.parent / os.readlink(path)))
        candidates = {target, target.resolve(strict=False)}
        return any(candidate.is_relative_to(root) for candidate in candidates for root in roots)
    if not path.is_file():
        return False
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return False
    for root in roots:
        prefix = f"{root}{os.sep}"
        if prefix in text or _desktop_exec_value(prefix)[1:-1] in text:
            return True
    return False


class _DesktopParser(configparser.ConfigParser):
    """Desktop entry reader: keys keep their case, values keep ``%`` and ``:``."""

    def __init__(self) -> None:
        super().__init__(interpolation=None, strict=False, delimiters=("=",), allow_no_value=True)

    def optionxform(self, optionstr: str) -> str:
        return optionstr


@dataclass(frozen=True)
class _DesktopEntry:
    exec: str | None
    icon: str | None
    startup_wm_class: str | None
    categories: str | None


def _read_desktop_entry(path: Path) -> _DesktopEntry | None:
    """Return the ``[Desktop Entry]`` keys gitnest uses from ``path``, or ``None`` when it has none."""
    parser = _DesktopParser()
    try:
        parser.read_string(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, configparser.Error):
        return None
    if not parser.has_section("Desktop Entry"):
        return None
    section = parser["Desktop Entry"]

    def value(key: str) -> str | None:
        text = section.get(key)
        return text.strip() or None if text is not None else None

    return _DesktopEntry(value("Exec"), value("Icon"), value("StartupWMClass"), value("Categories"))


def _exec_command(value: str) -> str | None:
    """Return the file name of the program a desktop entry ``Exec`` runs, skipping ``env VAR=value``."""
    try:
        tokens = shlex.split(value)
    except ValueError:
        return None
    for token in tokens:
        if token == "env" or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", token):
            continue
        return PurePosixPath(token).name
    return None


def _hicolor_rank(parts: Sequence[str]) -> tuple[int, int] | None:
    """Rank an icon in ``share/icons/hicolor/SIZE/apps/``: scalable first, then larger sizes; ``None`` elsewhere."""
    for index in range(len(parts) - 5):
        if tuple(parts[index : index + 3]) == ("share", "icons", "hicolor") and parts[index + 4] == "apps":
            if len(parts) != index + 6:
                return None
            size = parts[index + 3]
            if size == "scalable":
                return (2, 0)
            match = re.fullmatch(r"(\d+)x\d+(?:@(\d+))?", size)
            return (1, int(match.group(1)) * int(match.group(2) or 1)) if match else (0, 0)
    return None


def _best_icon(paths: Sequence[Path], destination: Path) -> Path:
    """Pick among icon files: hicolor scalable, then the largest size, then SVG over PNG over XPM."""

    def rank(path: Path) -> tuple[int, int, int]:
        relative = _relative_to_destination(path, destination)
        hicolor = _hicolor_rank(relative.parts if relative is not None else ()) or (0, 0)
        return (*hicolor, -ICON_SUFFIXES.index(path.suffix.lower()))

    return max(sorted(paths), key=rank)


def _archive_icon(name: str, destination: Path, images: Sequence[Path]) -> Path | None:
    """Return the image a desktop entry's ``Icon`` names among ``images``, or ``None``."""
    if "/" in name:
        path = Path(name)
        inside = path.is_absolute() and _is_relative_to(path.resolve(strict=False), destination.resolve(strict=False))
        return path if inside and path.is_file() and path.suffix.lower() in ICON_SUFFIXES else None
    matches = [path for path in images if name in {path.stem, path.name}]
    return _best_icon(matches, destination) if matches else None


def _archive_metadata(destination: Path, extracted: Sequence[Path], selected: Sequence[Path]) -> ShortcutMetadata:
    """Find the icon an archive ships for the ``selected`` executables, used in place.

    First a desktop entry whose ``Exec`` runs one of them and whose ``Icon`` names an image in the
    archive (it also gives ``StartupWMClass`` and ``Categories``), else the only app icon under
    ``share/icons/hicolor/``. Nothing found gives empty metadata: command-line tools ship no icon.
    """
    files = sorted(path for path in extracted if path.is_file() and not path.is_symlink())
    images = [path for path in files if path.suffix.lower() in ICON_SUFFIXES]
    names = {path.name for path in selected}
    for desktop in (path for path in files if path.suffix == ".desktop"):
        entry = _read_desktop_entry(desktop)
        if entry is None or entry.exec is None or entry.icon is None or _exec_command(entry.exec) not in names:
            continue
        icon = _archive_icon(entry.icon, destination, images)
        if icon is not None:
            return ShortcutMetadata(icon, ICON_ARCHIVE, entry.startup_wm_class, entry.categories)
    hicolor = [
        path
        for path in images
        if _hicolor_rank((_relative_to_destination(path, destination) or PurePosixPath()).parts) is not None
    ]
    if len({path.stem for path in hicolor}) == 1:
        return ShortcutMetadata(_best_icon(hicolor, destination), ICON_ARCHIVE)
    return ShortcutMetadata()


def _store_icon(source: Path, destination: Path, suffix: str, members: Iterable[Path]) -> Path:
    """Copy ``source`` to ``DESTINATION/.gitnest-icon.SUFFIX``, replacing earlier copies.

    :raises FileExistsError: when that name is a file of the release itself (``members``).
    """
    target = destination / f"{ICON_COPY_STEM}{suffix}"
    member_paths = {path.resolve(strict=False) for path in members}
    if target.resolve(strict=False) in member_paths:
        raise FileExistsError(
            f"Icon target exists: {target} is a file of the release, so gitnest cannot store a copied icon there. "
            "Pass --icon with a path inside the installed version instead."
        )
    for old in destination.glob(f"{ICON_COPY_STEM}.*"):
        if old.resolve(strict=False) not in member_paths and (old.is_file() or old.is_symlink()):
            old.unlink()
    destination.mkdir(parents=True, exist_ok=True)
    temporary = destination / f"{ICON_COPY_STEM}.tmp"
    copyfile(source, temporary)
    os.replace(temporary, target)
    log.debug("Stored icon %s as %s", source, target)
    return target


def _check_icon_option(icon: str | Path | None, *, no_links: bool = False) -> None:
    """Raise before anything changes for an ``icon`` that cannot work: wrong type or missing absolute file.

    Paths relative to the installed version are checked once it exists. Outside Linux nothing is
    checked, since the icon is ignored there.
    """
    if icon is None:
        return
    if no_links:
        raise ValueError("--icon sets the icon of launcher shortcuts and cannot be used with --no-links")
    if not _desktop_entries():
        return
    if Path(str(icon)).suffix.lower() not in ICON_SUFFIXES:
        raise ValueError(f"Unsupported icon file: {icon}. Shortcut icons must be .png, .svg, or .xpm images.")
    path = Path(str(icon)).expanduser()
    if path.is_absolute() and not path.is_file():
        raise ValueError(f"Icon file not found: {path}")


def _option_icon(destination: Path, icon: str | Path, members: Iterable[Path]) -> Path:
    """Resolve ``--icon``: a file inside the version as is, or a copy of a file outside it.

    :raises ValueError: for another image type, a missing file, or a relative path leaving the version.
    """
    _check_icon_option(icon)
    path = Path(str(icon)).expanduser()
    if path.is_absolute():
        if _is_relative_to(path.resolve(strict=False), destination.resolve(strict=False)):
            return path
        return _store_icon(path, destination, path.suffix.lower(), members)
    try:
        target = _target_path(destination, _safe_member_path(str(icon)))
    except ValueError:
        raise ValueError(f"Icon path must stay inside the installed version {destination}: {icon}") from None
    if not target.is_file():
        raise ValueError(f"Icon file not found in the installed version {destination}: {icon}")
    return target


class _AppImageReadError(Exception):
    """Why an AppImage's desktop entry or icon could not be read; it becomes an install note."""


class _AppImageReader:
    """Extracts single root files of an AppImage with its own ``--appimage-extract PATTERN``."""

    def __init__(self, appimage: Path, workdir: Path) -> None:
        self.appimage = appimage
        self.workdir = workdir
        self.root = workdir / "squashfs-root"
        self.calls = 0

    def extract(self, pattern: str) -> None:
        if self.calls >= APPIMAGE_EXTRACT_CALLS:
            raise _AppImageReadError(f"it needed more than {APPIMAGE_EXTRACT_CALLS} extraction runs")
        self.calls += 1
        command = [str(self.appimage), "--appimage-extract", pattern]
        environment = {key: value for key, value in os.environ.items() if key != "APPIMAGE_EXTRACT_AND_RUN"}
        log.debug("Running: %s", shlex.join(command))
        try:
            result = subprocess.run(
                command,
                cwd=self.workdir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env=environment,
                timeout=APPIMAGE_EXTRACT_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise _AppImageReadError(
                f"--appimage-extract did not finish within {APPIMAGE_EXTRACT_TIMEOUT} seconds"
            ) from None
        except OSError as exc:
            raise _AppImageReadError(
                f"it could not run ({exc.strerror or exc}); it may be built for another architecture"
            ) from None
        if result.returncode != 0:
            raise _AppImageReadError(
                f"--appimage-extract exited with code {result.returncode}; it may be a type 1 or damaged AppImage"
            )

    def follow(self, path: Path) -> Path | None:
        """Return the regular file ``path`` is, or the one it links to (one level, extracted on demand)."""
        if not path.is_symlink():
            return path if path.is_file() else None
        link = os.readlink(path)
        relative = posixpath.normpath(posixpath.join(path.parent.relative_to(self.root).as_posix(), link))
        if posixpath.isabs(link) or relative == ".." or relative.startswith("../"):
            raise _AppImageReadError(f"{path.name} links outside the AppImage")
        self.extract(glob.escape(relative))
        target = self.root / relative
        if target.is_symlink() or not target.is_file():
            return None
        if not _is_relative_to(target.resolve(), self.root.resolve()):
            raise _AppImageReadError(f"{path.name} links outside the AppImage")
        return target

    def desktop_entry(self) -> _DesktopEntry | None:
        self.extract("*.desktop")
        entries = sorted(self.root.glob("*.desktop")) if self.root.is_dir() else []
        path = self.follow(entries[0]) if entries else None
        return _read_desktop_entry(path) if path is not None else None

    def icon(self, name: str | None) -> tuple[Path, str]:
        """Return the icon file and its type: the root image ``name`` names, else ``.DirIcon``."""
        if name and "/" not in name:
            named = Path(name).suffix.lower() in ICON_SUFFIXES
            self.extract(glob.escape(name) if named else f"{glob.escape(name)}.*")
            for candidate in [self.root / name] if named else [self.root / f"{name}{suffix}" for suffix in ICON_SUFFIXES]:
                if candidate.is_symlink() or candidate.is_file():
                    found = self.follow(candidate)
                    if found is not None:
                        suffix = found.suffix.lower()
                        return found, suffix if suffix in ICON_SUFFIXES else candidate.suffix.lower()
        self.extract(".DirIcon")
        dir_icon = self.root / ".DirIcon"
        found = self.follow(dir_icon) if dir_icon.is_symlink() or dir_icon.exists() else None
        if found is None:
            missing = f"no {name} image at its root and " if name else ""
            raise _AppImageReadError(f"it has {missing}no readable .DirIcon")
        sniffed = _sniff_icon(found)
        if sniffed is None:
            raise _AppImageReadError(".DirIcon is neither a PNG nor an SVG image")
        return found, sniffed


def _sniff_icon(path: Path) -> str | None:
    """Return ``.png`` or ``.svg`` from the leading bytes of ``path``, or ``None``."""
    with path.open("rb") as file:
        head = file.read(512)
    if head.startswith(PNG_SIGNATURE):
        return ".png"
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    return ".svg" if text.startswith((b"<svg", b"<?xml")) else None


def _appimage_metadata(appimage: Path, destination: Path) -> tuple[ShortcutMetadata, tuple[str, ...]]:
    """Read an AppImage's root desktop entry and icon without starting the app.

    Runs the AppImage's runtime with ``--appimage-extract PATTERN`` in a temporary directory (stdin
    closed, a timeout per run, at most :data:`APPIMAGE_EXTRACT_CALLS` runs), copies the icon to
    ``DESTINATION/.gitnest-icon.EXT``, and takes ``StartupWMClass`` and ``Categories`` from the
    desktop entry. A failure becomes a note and keeps what was read so far.
    """
    entry: _DesktopEntry | None = None
    icon_path: Path | None = None
    notes: tuple[str, ...] = ()
    with tempfile.TemporaryDirectory(prefix="gitnest-appimage-") as workdir, ui.spinner(f"Reading the icon of {appimage.name}"):
        reader = _AppImageReader(appimage, Path(workdir))
        try:
            entry = reader.desktop_entry()
            source, suffix = reader.icon(entry.icon if entry is not None else None)
            icon_path = _store_icon(source, destination, suffix, ())
        except (_AppImageReadError, OSError) as exc:
            notes = (f"Could not read the AppImage icon: {exc}",)
    return (
        ShortcutMetadata(
            icon_path=icon_path,
            icon_source=ICON_APPIMAGE if icon_path is not None else None,
            startup_wm_class=entry.startup_wm_class if entry is not None else None,
            categories=entry.categories if entry is not None else None,
        ),
        notes,
    )


def _shortcut_metadata(
    destination: Path,
    kind: str,
    executables: Sequence[Path],
    *,
    members: Sequence[Path],
    icon: str | Path | None,
) -> tuple[ShortcutMetadata, tuple[str, ...]]:
    """Return the icon and window metadata of shortcuts that run ``executables``, and notes.

    ``icon`` replaces detection; otherwise AppImages are read and archives (``members`` are their
    extracted files) searched. Only Linux shortcuts carry metadata: elsewhere nothing is read and
    ``icon`` is ignored with a note.
    """
    if not _desktop_entries():
        notes = (f"Shortcut icons apply on Linux only; --icon {icon} was ignored.",) if icon is not None else ()
        return ShortcutMetadata(), notes
    if icon is not None:
        return ShortcutMetadata(_option_icon(destination, icon, members), ICON_OPTION), ()
    if kind == INSTALL_APPIMAGE and executables:
        return _appimage_metadata(executables[0], destination)
    if kind == INSTALL_ARCHIVE:
        return _archive_metadata(destination, members, executables), ()
    return ShortcutMetadata(), ()


def _unused_icon_notes(icon: str | Path | None) -> tuple[str, ...]:
    """Explain that ``icon`` was not used because bare executables get no user-menu shortcut."""
    if icon is None:
        return ()
    return (f"Bare executables get no user-menu shortcut, so --icon {icon} was not used.",)


def _remove_copied_icon(metadata: ShortcutMetadata) -> None:
    if metadata.icon_path is not None and metadata.icon_path.name.startswith(f"{ICON_COPY_STEM}."):
        metadata.icon_path.unlink(missing_ok=True)


@dataclass(frozen=True)
class _Launchers:
    """What :func:`_create_launchers` created: paths, the shortcuts' metadata, and notes."""

    executable_paths: tuple[Path, ...] = ()
    link_paths: tuple[Path, ...] = ()
    shortcut_paths: tuple[Path, ...] = ()
    metadata: ShortcutMetadata = field(default_factory=ShortcutMetadata)
    notes: tuple[str, ...] = ()

    def info_fields(self) -> dict[str, Any]:
        """The :class:`InstallInfo` fields for launchers and the shortcut icon."""
        return {
            "link_paths": self.link_paths,
            "shortcut_paths": self.shortcut_paths,
            "icon_path": self.metadata.icon_path,
            "icon_source": self.metadata.icon_source,
            "startup_wm_class": self.metadata.startup_wm_class,
            "categories": self.metadata.categories,
        }


def _create_launchers(
    context: _InstallContext,
    candidates: Sequence[Path],
    *,
    kind: str,
    links: Sequence[LinkSpec] | None,
    no_links: bool,
    members: Sequence[Path] = (),
    icon: str | Path | None = None,
) -> _Launchers:
    """Create launchers and shortcuts for the selected executables, or none at all.

    Every path is checked first, so a taken name fails without creating anything; then the
    shortcuts' icon is found (``icon``, the AppImage's own, or one the archive ``members`` ship),
    so nothing is read or run for an install without launchers. A later failure removes the
    launchers created so far and a copied icon.
    """
    shortcuts = _creates_shortcuts(kind)
    selected = _select_links(
        context.destination,
        candidates,
        repo=context.repo,
        links=links,
        no_links=no_links,
        shortcuts=shortcuts,
    )
    if not selected:
        return _Launchers(notes=(f"No launchers were created, so --icon {icon} was not used.",) if icon is not None else ())
    _check_launcher_paths(_launcher_targets((name for name, _target in selected), shortcuts=shortcuts))
    targets = [(name, target.resolve(strict=False)) for name, target in selected]
    if shortcuts:
        metadata, notes = _shortcut_metadata(
            context.destination, kind, [target for _name, target in targets], members=members, icon=icon
        )
    else:
        metadata, notes = ShortcutMetadata(), _unused_icon_notes(icon)

    executable_paths: list[Path] = []
    link_paths: list[Path] = []
    shortcut_paths: list[Path] = []
    try:
        for launcher_name, target in targets:
            _make_executable(target)
            executable_paths.append(target)
            link_paths.append(_create_bin_link(launcher_name, target))
            if shortcuts:
                shortcut_paths.append(_create_shortcut(launcher_name, target, metadata))
                log.debug("Created launcher %s and shortcut %s for %s", link_paths[-1], shortcut_paths[-1], target)
            else:
                log.debug("Created launcher %s for %s", link_paths[-1], target)
    except BaseException:
        log.debug("Removing launchers created before the failure")
        _remove_paths((*link_paths, *shortcut_paths))
        _remove_copied_icon(metadata)
        raise
    return _Launchers(tuple(executable_paths), tuple(link_paths), tuple(shortcut_paths), metadata, notes)


def _path_separator() -> str:
    return ";" if sys.platform == "win32" else ":"


def _path_entries(value: str) -> set[str]:
    return {entry for entry in value.split(_path_separator()) if entry}


def _path_contains(value: str, target: Path) -> bool:
    return str(target) in _path_entries(value)


def _file_contains_path(path: Path, target: Path) -> bool:
    try:
        return str(target) in path.read_text()
    except FileNotFoundError:
        return False


def _append_text_once(path: Path, target: Path, text: str) -> bool:
    if _file_contains_path(path, target):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = "\n" if path.exists() and path.stat().st_size else ""
    with path.open("a") as file_obj:
        file_obj.write(f"{prefix}{text}")
    return True


def _posix_shell_path() -> Path:
    shell = Path(os.environ.get("SHELL", "")).name.lower()
    if shell == "bash":
        return Path.home() / ".bashrc"
    if shell == "zsh":
        return Path.home() / ".zshrc"
    return Path.home() / ".profile"


def _ensure_posix_path(target: Path) -> EnsurePathInfo:
    if _path_contains(os.environ.get("PATH", ""), target):
        return EnsurePathInfo(
            target_path=target,
            changed=False,
            already_configured=True,
            method="environment",
            notes=(f"Launcher directory {target} is already on PATH.",),
        )

    shell_path = _posix_shell_path()
    line = f"# Added by gitnest ensurepath\nexport PATH=\"$PATH\":{shlex.quote(str(target))}\n"
    changed = _append_text_once(shell_path, target, line)
    return EnsurePathInfo(
        target_path=target,
        changed=changed,
        already_configured=not changed,
        method="shell_file",
        modified_path=shell_path,
        notes=(
            f"Launcher directory {target} was added to {shell_path}. Restart the shell or source the file.",
        )
        if changed
        else (f"Launcher directory {target} is already in {shell_path}.",),
    )


def _powershell_profile_path() -> Path:
    home = Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or str(Path.home()))
    return home / "Documents" / "WindowsPowerShell" / "Microsoft.PowerShell_profile.ps1"


def _powershell_path_line(target: Path) -> str:
    escaped = str(target).replace("'", "''")
    return (
        "# Added by gitnest ensurepath\n"
        f"if (($env:Path -split ';') -notcontains '{escaped}') "
        f"{{ $env:Path = \"$env:Path;{escaped}\" }}\n"
    )


def _ensure_powershell_path(target: Path, registry_error: OSError | ImportError | None) -> EnsurePathInfo:
    profile_path = _powershell_profile_path()
    changed = _append_text_once(profile_path, target, _powershell_path_line(target))
    notes: tuple[str, ...]
    if changed:
        if registry_error is None:
            notes = (f"Launcher directory {target} was added to the PowerShell profile.",)
        else:
            notes = (
                f"Windows user PATH registry update failed: {registry_error}",
                f"Launcher directory {target} was added to the PowerShell profile instead.",
            )
    else:
        notes = (f"Launcher directory {target} is already in the PowerShell profile.",)
    return EnsurePathInfo(
        target_path=target,
        changed=changed,
        already_configured=not changed,
        method="powershell_profile",
        modified_path=profile_path,
        notes=notes,
    )


def _ensure_windows_registry_path(target: Path) -> EnsurePathInfo:
    try:
        import winreg as winreg_module
    except ImportError as exc:
        return _ensure_powershell_path(target, exc)
    winreg: Any = winreg_module

    registry_path = r"Environment"
    registry_key = r"HKEY_CURRENT_USER\Environment\Path"
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, registry_path) as key:
            try:
                current_path, _value_type = winreg.QueryValueEx(key, "Path")
            except OSError:
                current_path = ""
            if not isinstance(current_path, str):
                current_path = ""
            if _path_contains(current_path, target):
                return EnsurePathInfo(
                    target_path=target,
                    changed=False,
                    already_configured=True,
                    method="windows_registry",
                    registry_key=registry_key,
                    notes=(f"Launcher directory {target} is already in the Windows user PATH.",),
                )
            separator = _path_separator() if current_path else ""
            new_path = f"{current_path}{separator}{target}"
            value_type = winreg.REG_EXPAND_SZ if "%" in new_path else winreg.REG_SZ
            winreg.SetValueEx(key, "Path", 0, value_type, new_path)
    except OSError as exc:
        return _ensure_powershell_path(target, exc)

    return EnsurePathInfo(
        target_path=target,
        changed=True,
        already_configured=False,
        method="windows_registry",
        registry_key=registry_key,
        notes=(f"Launcher directory {target} was added to the Windows user PATH. Restart shells to use it.",),
    )


def ensure_path() -> EnsurePathInfo:
    """Ensure the launcher directory is on the user PATH, creating it when missing.

    The launcher directory is ``BIN_DIR`` when configured, else ``$XDG_BIN_HOME``,
    else ``~/.local/bin`` (see :func:`gitnest.config.bin_dir`).
    """
    target = _bin_dir()
    target.mkdir(parents=True, exist_ok=True)
    if _path_contains(os.environ.get("PATH", ""), target):
        return EnsurePathInfo(
            target_path=target,
            changed=False,
            already_configured=True,
            method="environment",
            notes=(f"Launcher directory {target} is already on PATH.",),
        )
    if sys.platform == "win32":
        return _ensure_windows_registry_path(target)
    return _ensure_posix_path(target)


def _local_package_error(
    path: Path,
    *,
    untrusted: bool,
    provider: str | None,
    owner: str | None,
    repo: str | None,
    tag: str | None,
    sha256: str | None = None,
) -> ValueError:
    kind = syspkg.package_kind(path) or ""
    try:
        manager = syspkg.manager_for(kind)
    except ValueError as exc:
        return ValueError(f"gitnest does not install system packages, and {exc}.")
    context: str | None = None
    if untrusted:
        context = format_target(provider or "PROVIDER", owner or "OWNER", repo or "REPO", tag or "TAG")
    else:
        try:
            _install_context(path)
        except ValueError:
            context = "PROVIDER/OWNER/REPO/TAG"
    command = syspkg.install_handoff_command(manager, path, context, sha256=sha256)
    return ValueError(f"gitnest does not install system packages. Run:\n  {command}")


INSTALLER_HANDOFF_MESSAGE = "gitnest does not run installers"


def _installer_handoff(
    path: Path, context: str | None = None, *, origin: str | None = None, sha256: str | None = None
) -> HandoffInfo:
    """Return the handoff of the Windows installer ``path``: run it in PowerShell, wait, then confirm.

    ``sha256`` is the verified digest the confirm command passes with ``--sha256``.
    """
    return HandoffInfo(
        kind=INSTALL_WINDOWS_INSTALLER,
        command=installers.handoff_command(path, context, origin=origin, sha256=sha256),
        installer_command=installers.installer_command(path),
        confirm_command=installers.confirm_command(path, context, origin=origin, sha256=sha256),
    )


def _local_installer_error(
    path: Path,
    *,
    untrusted: bool,
    provider: str | None,
    owner: str | None,
    repo: str | None,
    tag: str | None,
    sha256: str | None = None,
) -> ValueError:
    """Return the error for installing a local Windows installer, carrying its handoff command."""
    context: str | None = None
    if untrusted:
        context = format_target(provider or "PROVIDER", owner or "OWNER", repo or "REPO", tag or "TAG")
    else:
        try:
            _install_context(path)
        except ValueError:
            context = "PROVIDER/OWNER/REPO/TAG"
    command = _installer_handoff(path, context, sha256=sha256).command
    return ValueError(f"{INSTALLER_HANDOFF_MESSAGE}. Run in PowerShell:\n  {command}")


def _system_package_uninstall_check(
    record: InstallRecord,
    *,
    keep_source: bool,
    confirm: bool,
) -> RemovedVersionInfo | None:
    """Return the uninstall handoff, or ``None`` when a confirmed removal may proceed."""
    manager = str(record.data.get("package_manager") or "")
    package = str(record.data.get("package_name") or "")
    if manager not in syspkg.MANAGER_KINDS or not package:
        raise ValueError(f"System package record {record.id} lacks package details")
    if not confirm:
        command = syspkg.uninstall_handoff_command(manager, package, record.repo_key, record.id)
        handoff = HandoffInfo(
            kind=INSTALL_SYSTEM_PACKAGE,
            package_manager=manager,
            command=command,
            confirm_command=syspkg.confirm_uninstall_command(record.repo_key, record.id),
            package_name=package,
        )
        return RemovedVersionInfo(
            tag=record.tag,
            install_id=record.id,
            destination=record.destination,
            keep_source=keep_source,
            metadata_removed=False,
            notes=(f"gitnest does not remove system packages. Run: {command}",),
            handoff=handoff,
        )
    remaining = syspkg.installed_versions(package, syspkg.MANAGER_KINDS[manager])
    if remaining:
        raise ValueError(
            f"Package {package} is still installed ({', '.join(remaining)}); "
            f"run: {syspkg.remove_command(manager, package)}"
        )
    return None


def _installer_uninstall_note(record: InstallRecord) -> str:
    """Say that the program a ``windows_installer`` record installed must be removed from Windows Settings."""
    names = [item.name for item in _record_programs(record)]
    subject = ", ".join(names) if names else record.repo
    return f"gitnest does not run uninstallers: remove {subject} from Windows Settings > Apps."


def _check_shared_destination(data: dict[str, Any], record: InstallRecord, *, keep_source: bool) -> None:
    """Raise before anything changes when removing ``record`` would delete a directory another record uses."""
    if not _should_remove_destination(record, keep_source=keep_source):
        return
    other_records = [
        item
        for item in installed_records(data)
        if item.repo_key == record.repo_key and item.id != record.id and item.destination == record.destination
    ]
    if other_records:
        choices = ", ".join(item.id for item in other_records)
        raise ValueError(f"Cannot remove shared tag directory; other install records use it: {choices}")


def _uninstall_version(
    data: dict[str, Any],
    record: InstallRecord,
    *,
    keep_source: bool,
    confirm: bool = False,
) -> RemovedVersionInfo:
    """Remove one installed version and its recorded artifacts, then save ``data`` without its record."""
    if record.data.get("kind") == INSTALL_SYSTEM_PACKAGE:
        handoff = _system_package_uninstall_check(record, keep_source=keep_source, confirm=confirm)
        if handoff is not None:
            return handoff
    elif confirm:
        raise ValueError("--confirm only applies to system package records; run gitnest uninstall without it")
    _check_shared_destination(data, record, keep_source=keep_source)
    remove_destination = _should_remove_destination(record, keep_source=keep_source)

    notes: list[str] = []
    removed_paths: list[Path] = []
    missing_paths: list[Path] = []
    kept_paths: list[Path] = []

    # pipx runs first: when it fails, the record, launchers, and files stay untouched.
    pipx_name = record.data.get("pipx_name")
    pipx_process_id: int | None = None
    pipx_exit_code: int | None = None
    if isinstance(pipx_name, str) and pipx_name:
        pipx_process_id, pipx_exit_code, pipx_note = _pipx_uninstall(pipx_name)
        if pipx_note is not None:
            notes.append(pipx_note)
    else:
        pipx_name = None

    launcher_paths = (*_record_paths(record, "link_paths"), *_record_paths(record, "shortcut_paths"))
    owned_launchers: list[Path] = []
    for launcher in launcher_paths:
        if _path_taken(launcher) and not _launcher_owned(launcher, record.destination):
            kept_paths.append(launcher)
            notes.append(f"Kept {launcher}: it no longer points to this app, so another tool may own it.")
        else:
            owned_launchers.append(launcher)
    removed, missing = _remove_paths(owned_launchers)
    removed_paths.extend(removed)
    missing_paths.extend(missing)

    if record.data.get("kind") == INSTALL_WINDOWS_INSTALLER:
        notes.append(_installer_uninstall_note(record))
    if record.data.get("kind") == INSTALL_PYTHON_WHEEL:
        notes.append(_venv_uninstall_note(record))

    if keep_source:
        kept_paths.append(record.destination)
    elif remove_destination:
        with ui.spinner(f"Removing {record.destination}"):
            removed, missing = _remove_paths((record.destination,))
        removed_paths.extend(removed)
        missing_paths.extend(missing)
    else:
        source_path = _record_path(record, "source_path")
        if source_path is not None:
            removed, missing = _remove_paths((source_path,))
            removed_paths.extend(removed)
            missing_paths.extend(missing)

    delete_install_record(data, record.repo_key, record.id)
    save_metadata(data, _metadata_file())
    if missing_paths:
        missing_note = ", ".join(str(path) for path in missing_paths)
        notes.append(f"Already missing paths were ignored: {missing_note}")

    return RemovedVersionInfo(
        tag=record.tag,
        install_id=record.id,
        destination=record.destination,
        keep_source=keep_source,
        removed_paths=tuple(removed_paths),
        kept_paths=tuple(kept_paths),
        missing_paths=tuple(missing_paths),
        pipx_name=pipx_name,
        pipx_process_id=pipx_process_id,
        pipx_exit_code=pipx_exit_code,
        metadata_removed=True,
        notes=tuple(notes),
    )


@dataclass(frozen=True)
class _LauncherMove:
    name: str
    executable: Path


def _launcher_name(path: Path) -> str:
    return path.stem if path.suffix.lower() == ".cmd" else path.name


def _owned_by_app(path: Path, records: Sequence[InstallRecord]) -> bool:
    """Return whether the launcher or shortcut ``path`` runs a file of any installed version in ``records``."""
    return any(_launcher_owned(path, record.destination) for record in records)


def _relative_to_destination(path: Path, destination: Path) -> PurePosixPath | None:
    for root in (destination, destination.resolve(strict=False)):
        for candidate in (path, path.resolve(strict=False)):
            if candidate.is_relative_to(root):
                return PurePosixPath(*candidate.relative_to(root).parts)
    return None


def _installed_file(record: InstallRecord) -> Path:
    """Return the AppImage or standalone executable file that ``record`` installed."""
    for path in (*_record_paths(record, "executable_paths"), *_record_paths(record, "extracted_paths")):
        if path.is_file() and _relative_to_destination(path, record.destination) is not None:
            return path
    raise ValueError(f"{_version_label(record)} has no installed file in {record.destination}")


def _map_launchers(sources: Sequence[InstallRecord], target: InstallRecord) -> tuple[_LauncherMove, ...]:
    """Map every launcher of ``sources`` to the same executable inside ``target``.

    Archives keep the relative path; AppImages, bare executables, and standalone executables use
    the target's own file, whatever its (often versioned) name. A launcher of a single-file version
    moving to an archive runs the archive executable its name picks, as a name-only link would.
    """
    moves: list[_LauncherMove] = []
    seen: set[str] = set()
    single_file = target.data.get("kind") in SINGLE_FILE_KINDS
    for source in sources:
        links = _record_paths(source, "link_paths")
        executables = _record_paths(source, "executable_paths")
        for index, link in enumerate(links):
            name = _launcher_name(link)
            if name in seen:
                continue
            seen.add(name)
            if single_file:
                moves.append(_LauncherMove(name, _installed_file(target)))
                continue
            if source.data.get("kind") in SINGLE_FILE_KINDS:
                # A single file's name says nothing about the archive layout: pick by launcher name.
                moves.append(_LauncherMove(name, _resolve_named_link(target.destination, name, _switch_candidates(target))))
                continue
            relative = _relative_to_destination(executables[index], source.destination) if len(executables) == len(links) else None
            if relative is None:
                raise ValueError(
                    f"Cannot tell which executable launcher {name} runs in {_version_label(source)}; "
                    f"pass -l {name}:PATH with PATH inside {target.destination}."
                )
            executable = target.destination.joinpath(*relative.parts)
            if not executable.is_file():
                raise ValueError(
                    f"{_version_label(target)} has no {relative.as_posix()}, which launcher {name} runs; "
                    f"nothing was switched. Pass -l {name}:PATH to choose another executable."
                )
            moves.append(_LauncherMove(name, executable))
    return tuple(moves)


def _switch_candidates(target: InstallRecord) -> tuple[Path, ...]:
    if target.data.get("kind") in SINGLE_FILE_KINDS:
        return (_installed_file(target),)
    return _detect_executables(_record_paths(target, "extracted_paths"))


def _switch_to(
    data: dict[str, Any],
    target: InstallRecord,
    *,
    links: Sequence[LinkSpec] | None = None,
    choose_links: LaunchersChooser | None = None,
    icon: str | Path | None = None,
    detect: bool = False,
) -> SwitchInfo:
    """Make ``target`` the only active version of its app; see :func:`switch`.

    Launchers are retargeted first and the records saved last, so an interrupted switch leaves
    launchers that point into ``target`` while records still list them elsewhere; switching again
    completes it, since launchers owned by any version of the app may move.

    Shortcuts get the target record's icon and window metadata. ``icon`` sets a new icon and
    ``detect`` (updates) finds the target's own, after every check and before any launcher moves;
    either is then stored on the target record. ``icon`` also rewrites the shortcuts of an already
    active target.
    """
    records = _repo_records(data, target.repo_key)
    label = _version_label(target)
    if not _is_switchable(target):
        raise ValueError(
            f"{label} is a {target.data.get('kind')} install, which cannot switch versions; only archives, "
            "AppImages, bare executables, and standalone Windows executables can."
        )
    others = [record for record in _install_order(records) if _is_active(record) and record.id != target.id]
    for record in others:
        if not _is_switchable(record):
            raise ValueError(f"{_version_label(record)} is a {record.data.get('kind')} install, which cannot switch versions.")
    if not others and links is None and _is_active(target) and icon is None:
        current = ShortcutMetadata.from_record(target)
        return SwitchInfo(
            provider=target.provider,
            owner=target.owner,
            repo=target.repo,
            tag=target.tag,
            install_id=target.id,
            link_paths=_record_paths(target, "link_paths"),
            shortcut_paths=_record_paths(target, "shortcut_paths"),
            notes=(f"{label} is already active.",),
            icon_path=current.icon_path,
            icon_source=current.icon_source,
        )

    if links is not None:
        moves = tuple(
            _LauncherMove(name, path)
            for name, path in _resolve_links(target.destination, links, _switch_candidates(target))
        )
    elif others:
        moves = _map_launchers([target, *others] if _is_active(target) else others, target)
    elif _is_active(target):  # a new icon for the active version rewrites its own launchers in place
        moves = _map_launchers([target], target)
    elif choose_links is not None:
        token = _LINK_SHORTCUTS.set(_creates_shortcuts(target.data.get("kind")))
        try:
            chosen = choose_links(target.destination, _switch_candidates(target), target.repo)
        finally:
            _LINK_SHORTCUTS.reset(token)
        moves = tuple(_LauncherMove(name, path) for name, path in chosen)
    else:
        raise ValueError(
            f"No version of {target.repo_key} is active, so there are no launcher names to keep. "
            f"Pass -l NAME or -l NAME:PATH (PATH inside {target.destination}) to name the launchers."
        )
    if not moves:
        raise ValueError(f"No launchers were chosen; {label} stays inactive.")
    names = [planned.name for planned in moves]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise ValueError(f"Launcher names must differ: {', '.join(repeated)}")
    # The target's kind decides whether its launchers come with shortcuts (bare executables: none).
    shortcuts = _creates_shortcuts(target.data.get("kind"))
    for planned in moves:
        if not planned.executable.is_file():
            raise ValueError(f"Executable does not exist: {planned.executable}")
        for path in _launcher_targets((planned.name,), shortcuts=shortcuts):
            if _path_taken(path) and not _owned_by_app(path, records):
                raise FileExistsError(
                    f"{path} is not a launcher of {target.repo_key}, so another tool may own it; nothing was "
                    "switched. Remove it, or pass -l NAME:PATH to use another launcher name."
                )
    if not shortcuts:
        metadata, notes = ShortcutMetadata(), _unused_icon_notes(icon)
    elif icon is not None or detect:
        metadata, notes = _shortcut_metadata(
            target.destination,
            str(target.data.get("kind")),
            [planned.executable for planned in moves],
            members=_record_paths(target, "extracted_paths"),
            icon=icon,
        )
        metadata.store(target)
    else:
        metadata, notes = ShortcutMetadata.from_record(target), ()

    previous_paths = [
        path
        for record in (*others, target)
        for path in (*_record_paths(record, "link_paths"), *_record_paths(record, "shortcut_paths"))
    ]
    new_paths = set(_launcher_targets(names, shortcuts=shortcuts))
    link_paths: list[Path] = []
    shortcut_paths: list[Path] = []
    for planned in moves:
        _make_executable(planned.executable)
        link, shortcut = _point_launcher(planned.name, planned.executable, metadata, shortcut=shortcuts)
        link_paths.append(link)
        if shortcut is not None:
            shortcut_paths.append(shortcut)
        log.debug("Launcher %s (shortcut %s) now runs %s", link, shortcut, planned.executable)
    kept_notes: list[str] = []
    for path in previous_paths:
        if path in new_paths or not _path_taken(path):
            continue
        if _owned_by_app(path, records):
            _remove_paths((path,))
        else:
            kept_notes.append(f"Kept {path}: it no longer points to this app, so another tool may own it.")

    for record in (*others, target):
        record.data["link_paths"] = []
        record.data["shortcut_paths"] = []
        # Archive executables follow the launchers; single-file kinds keep their installed file
        # there, since _installed_file() finds it (a standalone .exe records it nowhere else).
        if record.data.get("kind") == INSTALL_ARCHIVE:
            record.data["executable_paths"] = []
    target.data["link_paths"] = [str(path) for path in link_paths]
    target.data["shortcut_paths"] = [str(path) for path in shortcut_paths]
    target.data["executable_paths"] = [str(planned.executable) for planned in moves]
    save_metadata(data, _metadata_file())

    previous = others[-1] if others else None
    return SwitchInfo(
        provider=target.provider,
        owner=target.owner,
        repo=target.repo,
        tag=target.tag,
        install_id=target.id,
        previous_tag=previous.tag if previous is not None else None,
        previous_install_id=previous.id if previous is not None else None,
        link_paths=tuple(link_paths),
        shortcut_paths=tuple(shortcut_paths),
        notes=(*notes, *kept_notes),
        icon_path=metadata.icon_path,
        icon_source=metadata.icon_source,
    )


def ask_launchers(destination: Path, candidates: Sequence[Path], repo: str) -> tuple[tuple[str, Path], ...]:
    """Ask on an interactive terminal which ``candidates`` get launchers, and their names, as installs do.

    Returns no launchers when stdin is not a terminal. Suits ``choose_links`` of :func:`switch`.
    """
    return _select_links(destination, candidates, repo=repo, links=None, no_links=False)


def switch(
    name: str,
    tag: str,
    *,
    install_id: str | None = None,
    links: Sequence[LinkSpec] | None = None,
    choose_links: LaunchersChooser | None = None,
    icon: str | Path | None = None,
) -> SwitchInfo:
    """Make the installed version ``tag`` of app ``name`` the only active version.

    ``name`` follows the :func:`uninstall` naming rules; ``install_id`` selects among versions with
    the same tag. The launchers and shortcuts of the active versions move to the target with the same
    names, running the same executable inside it: the same relative path for archives, and the
    target's own file for AppImages, bare executables, and standalone Windows executables (a
    launcher moving from such a file to an archive runs the archive executable its name picks).
    The previous versions stay installed, inactive. Only those kinds can switch. Bare executables
    have no shortcuts: switching to one removes the app's shortcuts, and switching to another
    kind creates them for its launchers.

    ``links`` gives the target exactly those launchers; owned launchers of previous versions with
    other names are removed. When no version is active and ``links`` is not given, ``choose_links``
    picks the launchers (for example :func:`ask_launchers`); without it the call raises suggesting
    ``-l NAME`` or ``-l NAME:PATH``.

    Every check runs before anything changes: a missing executable, a name-only link that picks no
    single executable, a launcher name held by a file that is not a launcher of this app, or a kind
    that cannot switch raises and leaves launchers and records as they were. Switching to the only
    active version changes nothing.

    :param links: :data:`LinkSpec` pairs. ``(name, path)`` runs ``path`` inside the target;
        ``(name, None)`` runs the target's executable named ``name`` (ignoring case,
        ``.AppImage``, and Windows suffixes such as ``.exe``), else its only executable, as in
        :func:`install`.
    :param icon: a new icon for the target's Linux shortcuts, stored with the target version:
        a path relative to it, or an absolute (or ``~``) path, copied into it (see :func:`install`).
        It is checked before anything changes. With ``icon``, switching to the active version
        rewrites its shortcuts with the new icon. Without it, the shortcuts show the icon stored
        with the target version, or none for versions installed before gitnest recorded icons.
    """
    _check_icon_option(icon)
    data = load_metadata(_metadata_file())
    matches = _matching_uninstall_records(data, name, tag=tag, install_id=install_id)
    if len(matches) > 1:
        raise _selection_error(matches)
    return _switch_to(data, matches[0], links=links, choose_links=choose_links, icon=icon)


def _apply_retention(
    repo_key: str, *, keep: int | None, keep_source: bool
) -> tuple[tuple[RemovedVersionInfo, ...], tuple[str, ...]]:
    """Uninstall the oldest inactive switchable versions of ``repo_key`` beyond ``keep``.

    Active versions and kinds that cannot switch are never removed. A failed removal becomes a note
    and keeps that version installed.
    """
    if keep is None:
        return (), ()
    data = load_metadata(_metadata_file())
    versions = [record for record in _install_order(_repo_records(data, repo_key)) if _is_switchable(record)]
    excess = len(versions) - keep
    removed: list[RemovedVersionInfo] = []
    notes: list[str] = []
    for record in versions:
        if excess <= 0:
            break
        if _is_active(record):
            continue
        excess -= 1
        try:
            removed.append(_uninstall_version(data, record, keep_source=keep_source))
        except (OSError, RuntimeError, ValueError) as exc:  # retention never fails the install or update
            notes.append(f"Could not remove {_version_label(record)} to keep {keep} versions (KEEP_VERSIONS): {exc}")
            data = load_metadata(_metadata_file())
    return tuple(removed), tuple(notes)


def _retention_notes(repo_key: str, keep: int | None, removed: Sequence[RemovedVersionInfo]) -> tuple[str, ...]:
    return tuple(f"Removed {repo_key} {item.tag} to keep {keep} versions (KEEP_VERSIONS)." for item in removed)


def installed_versions(
    name: str,
    *,
    tag: str | None = None,
    install_id: str | None = None,
) -> list[InstallRecord]:
    """Return the installed versions :func:`uninstall` would target, oldest first.

    Lets callers show them and ask before passing ``yes=True``.
    """
    data = load_metadata(_metadata_file())
    return _install_order(_matching_uninstall_records(data, name, tag=tag, install_id=install_id))


def uninstall(
    name: str,
    *,
    keep_source: bool = False,
    tag: str | None = None,
    install_id: str | None = None,
    confirm: bool = False,
    yes: bool = False,
) -> UninstallInfo:
    """Uninstall an app, or one of its installed versions, with their recorded artifacts.

    ``name`` is a ``provider/owner/repo`` key, or any trailing part of whole segments that identifies
    a single installed repository; ambiguous names raise with the matching keys. Without ``tag`` and
    ``install_id`` every installed version is removed; removing more than one needs ``yes=True``
    (see :func:`installed_versions` to list them first), otherwise ``ValueError`` is raised before
    anything changes. ``tag`` and ``install_id`` select one version and must both match.

    Removing the active version (one that owns launchers) while other versions that can switch remain,
    none of them active, first moves the launchers to the most recently installed of them and reports
    it in ``promoted``;
    when that is not possible the version is removed anyway, no version stays active, and ``notes``
    says why. Versions are removed one at a time, inactive ones first; a failure stops there and its
    exception notes name the versions already removed.

    Recorded launchers and shortcuts are removed only while they still point into the version's
    directory; others (for example replaced by another tool in the shared launcher directory) go to
    ``kept_paths`` with a note.

    Records with a ``pipx_name`` run ``pipx uninstall`` before anything else; if it fails (other than
    for an app pipx no longer has), ``RuntimeError`` is raised and that version stays.

    For ``system_package`` records, gitnest never removes the package: without ``confirm`` the version's
    entry carries a :class:`HandoffInfo` in ``handoff`` (package manager, package name,
    remove-and-confirm ``command``, and ``confirm_command`` alone) and keeps the record; with
    ``confirm`` it requires the package to be gone, then removes the record and (unless
    ``keep_source``) its directory.
    """
    data = load_metadata(_metadata_file())
    records = _install_order(_matching_uninstall_records(data, name, tag=tag, install_id=install_id))
    first = records[0]
    if len(records) > 1 and not yes:
        tags = ", ".join(record.tag for record in records)
        raise ValueError(
            f"{len(records)} installed versions of {first.repo_key} match ({tags}). Pass -y/--yes to uninstall "
            "them all, or select one with --tag or --id."
        )

    notes: list[str] = []
    promoted: SwitchInfo | None = None
    if len(records) == 1 and _is_active(first) and _is_switchable(first):
        others = [record for record in _install_order(_repo_records(data, first.repo_key)) if record.id != first.id]
        remaining = [record for record in others if _is_switchable(record)]
        # Another active version keeps the app usable; its launchers stay as they are.
        if remaining and not any(_is_active(record) for record in others):
            _check_shared_destination(data, first, keep_source=keep_source)
            newest = remaining[-1]
            try:
                promoted = _switch_to(data, newest)
            except (ValueError, FileExistsError) as exc:
                notes.append(
                    f"No version of {first.repo_key} is active now: {exc} Choose one with "
                    f"gitnest switch {first.repo_key} TAG."
                )
                data = load_metadata(_metadata_file())
                first = next(record for record in _repo_records(data, first.repo_key) if record.id == first.id)
            records = [first]

    ordered = [record for record in records if not _is_active(record)] + [record for record in records if _is_active(record)]
    removed: list[RemovedVersionInfo] = []
    for record in ordered:
        try:
            removed.append(_uninstall_version(data, record, keep_source=keep_source, confirm=confirm))
        except Exception as exc:
            if removed:
                exc.add_note(f"Already uninstalled: {', '.join(item.tag for item in removed)}")
            raise

    return UninstallInfo(
        name=name,
        provider=first.provider,
        owner=first.owner,
        repo=first.repo,
        removed=tuple(removed),
        promoted=promoted,
        notes=tuple(notes),
    )


def _rollback_version(install_id: str, repo_key: str, info: InstallInfo) -> None:
    """Remove a version installed by an update whose switch failed: its record and extracted files."""
    log.debug("Removing %s %s after a failed switch", repo_key, info.destination)
    data = load_metadata(_metadata_file())
    delete_install_record(data, repo_key, install_id)
    save_metadata(data, _metadata_file())
    if info.kind == INSTALL_ARCHIVE:
        _rollback_extracted(info.destination, info.extracted_paths, destination_existed=True)


def update(
    source: DownloadInfo | str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    new_tag: str | None = None,
    install_id: str | None = None,
    links: Sequence[LinkSpec] | None = None,
    no_links: bool = False,
    pipx: bool = False,
    pipx_suffix: str | None = None,
    selection: SelectionInputs | None = None,
    origin: str | None = None,
    ignore_platform: bool = False,
    choose_links: LaunchersChooser | None = None,
    icon: str | Path | None = None,
    sha256: str | None = None,
    require_digest: bool | None = None,
) -> UpdateInfo:
    """Install ``source`` as the new version of an installed app.

    Trusted sources take their context from ``APP_DIR/PROVIDER/OWNER/REPO/TAG/FILENAME``;
    untrusted sources need ``provider``, ``owner``, ``repo``, and ``new_tag``. ``tag`` and
    ``install_id`` select the installed version whose settings carry over (kind, pipx suffix);
    by default the active version, else the most recently installed one. ``selection`` is stored on
    the new install record (see :func:`install_from_url`). ``origin`` is the new file's origin (see
    :func:`install`); the old record's origin is never carried over.

    Archives, AppImages, bare executables, and standalone Windows executables are installed beside the installed
    versions, then the launchers of the active version move to the new one (see :func:`switch`;
    ``links`` gives the new version exactly those launchers), and version retention
    (``KEEP_VERSIONS``) removes the oldest inactive versions. The old version stays untouched until
    the new one is installed and active: when the switch fails, the new version is removed again and
    the error is raised. With ``no_links`` the new version is installed inactive. With no active
    version, the new one gets launchers as a new install would.

    pipx records stay pipx installs and keep the old record's ``pipx_suffix`` unless ``pipx_suffix``
    is given; pipx updates replace the old version, which appears in ``removed``.

    A source built for another platform, an invalid ``KEEP_VERSIONS`` setting, an already installed
    target tag, or a launcher name held by a file that is not a launcher of this app raises before
    anything changes (``ignore_platform`` skips the platform check, see :func:`install`).

    ``choose_links`` answers the launcher question when the new version gets launchers of its own
    (no version is active), as in :func:`install`; moved launchers are never asked about.

    :param links: launchers of the new version, as in :func:`install`; name-only links
        ``(name, None)`` resolve among the new version's executables. Without it, the active
        version's launchers move to the same executables in the new version.
    :param icon: icon of the new version's Linux shortcuts, as in :func:`install`. Without it, an
        icon the carried-over version got from ``icon``/``--icon`` is copied into the new version;
        otherwise the new version's own icon is detected (its AppImage, or its archive), so the
        shortcuts show the new release's icon.
    :param sha256: digest the new file must have, checked before anything changes (see
        :func:`install`). The old record's digest is never reused.
    :param require_digest: fail when the new file has no expected digest, as in :func:`install`.
    """
    path = _install_path(source)
    _check_origin(origin)
    _check_icon_option(icon, no_links=no_links)
    keep = config_keep_versions(CONF)
    if untrusted:
        context = _untrusted_context(provider, owner, repo, new_tag)
    else:
        if new_tag is not None:
            raise ValueError("A new tag can only be given for untrusted updates")
        context = _install_context(path)

    data = load_metadata(_metadata_file())
    repo_key = make_repo_key(context.provider, context.owner, context.repo)
    old_record = _carry_over_record(data, repo_key, tag=tag, install_id=install_id)
    repo_records = _repo_records(data, repo_key)
    installed_target = next((record for record in repo_records if record.tag == context.tag), None)
    if installed_target is not None:
        raise _already_installed_error(installed_target)

    old_kind = str(old_record.data.get("kind"))
    if old_kind == INSTALL_SYSTEM_PACKAGE:
        raise ValueError(
            "System package records update through gitnest install --update -D URL, which downloads the "
            "new package and prints the install-and-confirm command."
        )
    old_pipx_name = old_record.data.get("pipx_name")
    update_pipx = pipx or isinstance(old_pipx_name, str) and bool(old_pipx_name)
    old_pipx_suffix = old_record.data.get("pipx_suffix")
    # pipx_name already ends with the suffix; passing it as --suffix would install a different app name.
    update_pipx_suffix = pipx_suffix or (old_pipx_suffix if isinstance(old_pipx_suffix, str) else None)
    _check_update_kind(old_kind)
    _safe_update_source(path, pipx=update_pipx)
    _check_platform(path.name, ignore_platform=ignore_platform)
    verification = _local_verification(
        path, sha256=sha256, require_digest=require_digest, preset=_download_verification(source)
    )
    notes: list[str] = []
    if icon is None and not no_links:
        icon, icon_note = _carried_icon(old_record)
        notes.extend(icon_note)

    install_args: dict[str, Any] = {
        "untrusted": untrusted,
        "provider": context.provider if untrusted else None,
        "owner": context.owner if untrusted else None,
        "repo": context.repo if untrusted else None,
        "tag": context.tag if untrusted else None,
        "selection": selection,
        "origin": origin,
        "ignore_platform": ignore_platform,
        "choose_links": choose_links,
        "verification": verification,
    }
    if update_pipx or old_kind not in SWITCHABLE_KINDS:
        return _replace_version(
            path,
            data,
            old_record,
            context=context,
            keep_source=keep_source,
            links=links,
            no_links=no_links,
            pipx=update_pipx,
            pipx_suffix=update_pipx_suffix,
            install_args=install_args,
        )

    active = [record for record in _install_order(repo_records) if _is_active(record)]
    if not no_links:
        names = (
            [_link_spec(link).name for link in links]
            if links is not None
            else [_launcher_name(link) for record in active for link in _record_paths(record, "link_paths")]
        )
        # Fail before installing when another tool now owns a launcher name.
        _check_launcher_paths(
            _launcher_targets(names, shortcuts=not _is_bare_source(path)),
            owned=lambda launcher: _owned_by_app(launcher, repo_records),
        )

    switch_info: SwitchInfo | None = None
    if no_links or (not active and links is None):
        installed, _new_id = _install_local(
            path,
            keep_source=keep_source,
            links=None,
            no_links=no_links,
            side_by_side=False,
            retain=False,
            icon=icon,
            **install_args,
        )
        if no_links:
            notes.append(
                f"{repo_key} {context.tag} is installed but not active; run gitnest switch {repo_key} {context.tag} to use it."
            )
    else:
        # The new source stays until the switch succeeded, so a failed switch can be retried from it.
        installed, new_id = _install_local(
            path, keep_source=True, links=None, no_links=True, side_by_side=False, retain=False, **install_args
        )
        data = load_metadata(_metadata_file())
        new_record = next(record for record in _repo_records(data, repo_key) if record.id == new_id)
        try:
            switch_info = _switch_to(data, new_record, links=links, icon=icon, detect=True)
        except BaseException:
            _rollback_version(new_record.id, repo_key, installed)
            raise
        if not keep_source and installed.kind == INSTALL_ARCHIVE and installed.source_path.exists():
            _delete_source(installed.source_path, keep_source=False)
            installed = replace(installed, keep_source=False, source_removed=True)
            data = load_metadata(_metadata_file())
            for record in _repo_records(data, repo_key):
                if record.id == new_id:
                    record.data["keep_source"] = False
                    record.data["source_removed"] = True
            save_metadata(data, _metadata_file())

    removed, retention_notes = _apply_retention(repo_key, keep=keep, keep_source=keep_source)
    return UpdateInfo(
        provider=context.provider,
        owner=context.owner,
        repo=context.repo,
        new_tag=context.tag,
        install=installed,
        switch=switch_info,
        removed=removed,
        notes=(*notes, *retention_notes),
    )


def _carried_icon(record: InstallRecord) -> tuple[Path | None, tuple[str, ...]]:
    """Return the ``--icon`` image of ``record`` for an update to copy, with a note when it is gone."""
    metadata = ShortcutMetadata.from_record(record)
    if metadata.icon_source != ICON_OPTION or metadata.icon_path is None:
        return None, ()
    if not metadata.icon_path.is_file():
        note = (
            f"The --icon image of {_version_label(record)} is gone ({metadata.icon_path}); "
            "the new version's own icon is used if it has one."
        )
        return None, (note,)
    return metadata.icon_path, ()


def _replace_version(
    path: Path,
    data: dict[str, Any],
    old_record: InstallRecord,
    *,
    context: _InstallContext,
    keep_source: bool,
    links: Sequence[LinkSpec] | None,
    no_links: bool,
    pipx: bool,
    pipx_suffix: str | None,
    install_args: dict[str, Any],
) -> UpdateInfo:
    """Update a kind that keeps one version (pipx): uninstall the old version, then install ``path``."""
    notes: list[str] = []  # pipx apps have no launchers, so no shortcut icon either
    install_links = links
    if links is None and not no_links:
        install_links = _infer_link_specs(old_record)
        if not install_links and _record_paths(old_record, "link_paths"):
            notes.append("Could not infer old link specs; new install will not create links.")
    if install_links and not no_links and not pipx:
        # Fail before the old install is removed when another tool now owns a launcher name.
        _check_launcher_paths(
            _launcher_targets(_link_spec(link).name for link in install_links),
            owned=lambda launcher: _launcher_owned(launcher, old_record.destination),
        )

    removed = _uninstall_version(data, old_record, keep_source=keep_source)
    try:
        installed, _new_id = _install_local(
            path,
            keep_source=keep_source,
            links=install_links,
            no_links=no_links,
            pipx=pipx,
            pipx_suffix=pipx_suffix,
            side_by_side=False,
            retain=False,
            **install_args,
        )
    except Exception as exc:
        exc.add_note(f"The previous version {old_record.tag} was removed before the new install failed.")
        raise
    return UpdateInfo(
        provider=context.provider,
        owner=context.owner,
        repo=context.repo,
        new_tag=context.tag,
        install=installed,
        removed=(removed,),
        notes=tuple(notes),
    )


def install(
    source: DownloadInfo | str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    links: Sequence[LinkSpec] | None = None,
    no_links: bool = False,
    venv: str | Path | None = None,
    pipx: bool = False,
    pipx_suffix: str | None = None,
    update: bool = False,
    new_tag: str | None = None,
    install_id: str | None = None,
    selection: SelectionInputs | None = None,
    origin: str | None = None,
    ignore_platform: bool = False,
    choose_links: LaunchersChooser | None = None,
    icon: str | Path | None = None,
    sha256: str | None = None,
    require_digest: bool | None = None,
) -> InstallInfo | UpdateInfo:
    """Install a local release file and record it in ``APP_DIR/installs.yaml``.

    Trusted sources must be at ``APP_DIR/PROVIDER/OWNER/REPO/TAG/FILENAME`` for a
    known provider, which supplies the install context. With ``untrusted=True`` any
    path is accepted and ``provider``, ``owner``, ``repo``, and ``tag`` are required;
    the install goes to ``APP_DIR/PROVIDER/OWNER/REPO/TAG``. Record paths are always
    absolute, even for relative sources.

    Launchers go to the launcher directory (``BIN_DIR``, else ``$XDG_BIN_HOME``,
    else ``~/.local/bin``). Every launcher and shortcut name is checked first: a
    taken name raises ``FileExistsError`` before any launcher is created, and
    archive installs then remove their extracted files and keep the source.

    ``selection`` stores the asset selection inputs on the install record; it is
    set by :func:`install_from_url` and left empty for local-path installs.

    ``origin`` records where the file came from: a URL or a short description such
    as ``sourceforge``. It is informational only and never fetched; an empty or
    blank value raises ``ValueError``. :func:`install_from_url` sets it to the
    downloaded file URL.

    A file whose name marks another OS, architecture, or libc than this machine
    raises ``ValueError`` before anything changes (source archives and other names
    without platform tokens fit anywhere); ``ignore_platform`` skips the check.

    gitnest never runs Windows installers or system package managers: a ``.deb``/``.rpm``
    or a Windows installer (an ``.msi``, or an ``.exe`` whose name contains ``setup``,
    ``installer``, or ``install``) raises ``ValueError`` whose message carries the handoff
    command; record it afterwards with :func:`confirm_system_package` or
    :func:`confirm_windows_installer`. A pip or pipx run that fails raises
    :class:`InstallFailedError`, records nothing, and keeps the source.

    Installing another version of an app that already has an active version (one
    that owns launchers) installs it inactive: without ``links`` it gets no
    launchers and no question is asked, and the notes suggest :func:`switch`.
    A bare executable (a program file without an extension, see :func:`install_executable`)
    must be an ELF (Linux) or Mach-O (macOS) program for this machine, or ``ValueError`` is
    raised before anything changes; it gets launchers but no user-menu shortcuts.

    After an archive, AppImage, bare executable, or standalone executable install, version retention
    (``KEEP_VERSIONS``, default 3) uninstalls the oldest inactive versions of the
    app beyond that count; an invalid setting raises before anything changes.

    Without ``links`` or ``no_links``, the executables that get launchers are asked on an
    interactive terminal. ``choose_links`` (see :data:`LaunchersChooser`) is asked instead,
    with the destination, the detected executables, and the repository name, and stdin is
    never read; the names it returns are checked like ``links`` names (a taken name raises
    ``FileExistsError``), and returning none installs without launchers.

    :param links: launchers to create instead of asking, as :data:`LinkSpec` pairs.
        ``(name, path)`` runs ``path`` inside the installed version. ``(name, None)`` runs the
        executable that would be offered for launchers (the AppImage, bare executable, or standalone
        executable itself, or an executable detected in the extracted archive) whose file name is ``name``,
        ignoring case, ``.AppImage``, and Windows suffixes such as ``.exe``; when not exactly one
        matches, the only offered executable. When neither picks exactly one, ``ValueError``
        lists the offered executables before any launcher is created, and archive installs keep
        the source and remove their extracted files. ``[("rg", None)]`` links ``rg`` on Linux
        and macOS and ``rg.exe`` on Windows. Kinds that create no launchers (pipx apps, wheels,
        app bundles) ignore ``links``, and so do the handed-off kinds (Windows installers,
        system packages).
    :param icon: image the Linux user-menu shortcuts show, instead of the detected one: a path
        relative to the installed version, or an absolute (or ``~``) path, which is copied to
        ``DESTINATION/.gitnest-icon.EXT``. It must be a ``.png``, ``.svg``, or ``.xpm`` file;
        another type, a missing file, or ``no_links`` raises ``ValueError`` before any launcher
        is created. It replaces detection, including ``StartupWMClass`` and ``Categories``.
        Without it, launchers of an AppImage get the AppImage's own icon (read by running its
        runtime with ``--appimage-extract``, never the app), and archives the icon they ship for
        the linked executable (a matching desktop entry, else a single ``share/icons/hicolor``
        icon); when none is found the shortcut has no icon. On Windows and macOS shortcuts carry
        no icon: ``icon`` is ignored with a note. ``InstallInfo.icon_path`` and ``icon_source``
        report the result.
    :param sha256: digest the file must have (``--sha256``). The file is hashed before anything
        changes, and no request is made: for a local file this is the only expected digest. A
        mismatch raises :class:`DigestMismatchError` and keeps the file. Without it the record is
        ``unverified``, except for a :class:`DownloadInfo` source, which carries the verification
        of its download (forge digest or checksum file).
    :param require_digest: fail with :class:`DigestRequiredError` before anything changes when
        there is no expected digest; ``None`` reads ``REQUIRE_DIGEST``. ``.app`` directories are
        recorded with an ``unknown`` verification and refuse ``sha256`` and required verification.

    Every record keeps the file's SHA-256 digest and the verification outcome
    (``InstallInfo.verification``).
    """
    path = _install_path(source)
    _check_origin(origin)
    if update:
        if venv is not None:
            raise ValueError("--venv is not supported for updates")
        return globals()["update"](
            source,
            keep_source=keep_source,
            untrusted=untrusted,
            provider=provider,
            owner=owner,
            repo=repo,
            tag=tag,
            new_tag=new_tag,
            install_id=install_id,
            links=links,
            no_links=no_links,
            pipx=pipx,
            pipx_suffix=pipx_suffix,
            selection=selection,
            origin=origin,
            ignore_platform=ignore_platform,
            choose_links=choose_links,
            icon=icon,
            sha256=sha256,
            require_digest=require_digest,
        )
    if new_tag is not None or install_id is not None:
        raise ValueError("new_tag and install_id can only be used with update=True")
    info, _install_id = _install_local(
        path,
        keep_source=keep_source,
        untrusted=untrusted,
        provider=provider,
        owner=owner,
        repo=repo,
        tag=tag,
        links=links,
        no_links=no_links,
        venv=venv,
        pipx=pipx,
        pipx_suffix=pipx_suffix,
        selection=selection,
        origin=origin,
        ignore_platform=ignore_platform,
        choose_links=choose_links,
        icon=icon,
        sha256=sha256,
        require_digest=require_digest,
        preset=_download_verification(source),
    )
    return info


def _source_kind(path: Path, *, pipx: bool, ignore_platform: bool = False) -> str:
    """Return the install kind :func:`install` gives ``path``; raise like it for unsupported files.

    A bare executable is checked like :func:`install_executable` checks it, so a file that is not a
    program for this machine fails here already.
    """
    if syspkg.package_kind(path) is not None:
        return INSTALL_SYSTEM_PACKAGE
    if pipx:
        if not _check_file_ext(path, PIPX_EXTENSIONS):
            raise ValueError(f"Unsupported pipx install source: {path.name}")
        return INSTALL_PIPX
    if _is_archive_path(path):
        return INSTALL_ARCHIVE
    if _check_file_ext(path, ".whl"):
        raise ValueError(f"{path.name} is a wheel: install it with pipx, or with gitnest install --venv PATH")
    if _check_file_ext(path, [".exe", ".msi"]):
        return _windows_kind(path)
    if _check_file_ext(path, [".appimage", ".AppImage"]):
        return INSTALL_APPIMAGE
    if _check_file_ext(path, ".app") and path.is_dir():
        return INSTALL_APP_BUNDLE
    if _is_bare_source(path):
        _check_native_program(path, ignore_platform=ignore_platform)
        return INSTALL_EXECUTABLE
    raise ValueError(f"Unsupported install archive: {path.name}")


def check_install_source(
    path: str | Path,
    *,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    pipx: bool = False,
    ignore_platform: bool = False,
    sha256: str | None = None,
    require_digest: bool | None = None,
) -> InstallSource:
    """Check a local file as :func:`install` would, without changing anything.

    The file must exist. Trusted files take their release from ``APP_DIR/PROVIDER/OWNER/REPO/TAG/``;
    with ``untrusted=True``, ``provider``, ``owner``, ``repo``, and ``tag`` give it (see
    :func:`gitnest.remotes.parse_from_target` for ``--from`` text). The file name must fit this
    machine unless ``ignore_platform``. ``.deb``/``.rpm`` files report the ``system_package``
    kind: they are recorded with :func:`confirm_system_package` after the package manager
    installed them. Windows installers report ``windows_installer``: they are recorded with
    :func:`confirm_windows_installer` after the user or a front end ran them.

    The file is hashed and compared with ``sha256`` when given, without network access;
    ``InstallSource.verification`` reports the outcome, and ``require_digest`` refuses a file
    without ``sha256`` as :func:`install` would.

    :raises ValueError: with the message :func:`install` would raise, including
        :class:`DigestMismatchError` and :class:`DigestRequiredError`.
    """
    source = _install_path(path)
    if not source.exists():
        raise ValueError(f"File not found: {source}")
    _check_platform(source.name, ignore_platform=ignore_platform)
    context = _install_context(source, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    kind = _source_kind(source, pipx=pipx, ignore_platform=ignore_platform)
    return InstallSource(
        path=source,
        provider=context.provider,
        owner=context.owner,
        repo=context.repo,
        tag=context.tag,
        destination=context.destination,
        kind=kind,
        verification=_local_verification(source, sha256=sha256, require_digest=require_digest),
    )


def _switchable_source(path: Path) -> bool:
    if _is_archive_path(path) or _check_file_ext(path, ".appimage") or _is_bare_source(path):
        return True
    return _check_file_ext(path, ".exe") and _windows_kind(path) == INSTALL_WINDOWS_EXECUTABLE


def _install_local(
    path: Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    links: Sequence[LinkSpec] | None = None,
    no_links: bool = False,
    venv: str | Path | None = None,
    pipx: bool = False,
    pipx_suffix: str | None = None,
    selection: SelectionInputs | None = None,
    origin: str | None = None,
    ignore_platform: bool = False,
    side_by_side: bool = True,
    retain: bool = True,
    choose_links: LaunchersChooser | None = None,
    icon: str | Path | None = None,
    sha256: str | None = None,
    require_digest: bool | None = None,
    preset: Verification | None = None,
    verification: Verification | None = None,
) -> tuple[InstallInfo, str]:
    """Install ``path`` (see :func:`install`) and return the result and the new record ID.

    A pip or pipx run that fails records nothing and raises :class:`InstallFailedError`.

    ``side_by_side`` installs another version of an app with an active version without launchers;
    ``retain`` applies version retention afterwards. Updates turn both off and handle them.
    ``choose_links`` answers the launcher question of this install instead of the terminal.
    ``verification`` is an outcome already checked (updates verify before removing anything);
    otherwise the file is verified with ``sha256``, ``require_digest``, and ``preset`` (see
    :func:`_local_verification`) before anything changes.
    """
    token = _LINK_CHOOSER.set(choose_links)
    try:
        return _install_local_with(
            path,
            keep_source=keep_source,
            untrusted=untrusted,
            provider=provider,
            owner=owner,
            repo=repo,
            tag=tag,
            links=links,
            no_links=no_links,
            venv=venv,
            pipx=pipx,
            pipx_suffix=pipx_suffix,
            selection=selection,
            origin=origin,
            ignore_platform=ignore_platform,
            side_by_side=side_by_side,
            retain=retain,
            icon=icon,
            sha256=sha256,
            require_digest=require_digest,
            preset=preset,
            verification=verification,
        )
    finally:
        _LINK_CHOOSER.reset(token)


def _install_local_with(
    path: Path,
    *,
    keep_source: bool,
    untrusted: bool,
    provider: str | None,
    owner: str | None,
    repo: str | None,
    tag: str | None,
    links: Sequence[LinkSpec] | None,
    no_links: bool,
    venv: str | Path | None,
    pipx: bool,
    pipx_suffix: str | None,
    selection: SelectionInputs | None,
    origin: str | None,
    ignore_platform: bool,
    side_by_side: bool,
    retain: bool,
    icon: str | Path | None,
    sha256: str | None,
    require_digest: bool | None,
    preset: Verification | None,
    verification: Verification | None,
) -> tuple[InstallInfo, str]:
    keep = config_keep_versions(CONF)
    _check_icon_option(icon, no_links=no_links)
    _check_platform(path.name, ignore_platform=ignore_platform)
    handoff = syspkg.package_kind(path) is not None or platforms.is_windows_installer_name(path.name)
    if verification is None and handoff:
        # A handoff command carries the digest the file was just verified against.
        verification = _local_verification(path, sha256=sha256, require_digest=require_digest, preset=preset)
    pinned = verification.sha256 if verification is not None and verification.verified else None
    # Handoffs come before the install context, so files outside the layout still get a command,
    # with --untrusted --from placeholders.
    if syspkg.package_kind(path) is not None:
        raise _local_package_error(
            path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag, sha256=pinned
        )
    if platforms.is_windows_installer_name(path.name):
        raise _local_installer_error(
            path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag, sha256=pinned
        )
    context = _install_context(path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    if verification is None:
        verification = _local_verification(path, sha256=sha256, require_digest=require_digest, preset=preset)
    repo_key = make_repo_key(context.provider, context.owner, context.repo)
    extra_notes: list[str] = []
    if side_by_side and not pipx and links is None and not no_links and _switchable_source(path):
        active = [
            record for record in _install_order(_repo_records(load_metadata(_metadata_file()), repo_key))
            if _is_active(record)
        ]
        if active:
            no_links = True
            extra_notes.append(
                f"{_version_label(active[-1])} stays active; {context.tag} is installed without launchers. "
                f"Run gitnest switch {repo_key} {context.tag} to use it."
            )
    if pipx:
        info = install_pipx(
            path,
            keep_source=keep_source,
            untrusted=untrusted,
            provider=provider,
            owner=owner,
            repo=repo,
            tag=tag,
            suffix=pipx_suffix,
        )
    elif _check_file_ext(path, [".tar", ".tgz", ".tar.gz"]):
        info = install_tar(
            path,
            keep_source=keep_source,
            untrusted=untrusted,
            provider=provider,
            owner=owner,
            repo=repo,
            tag=tag,
            links=links,
            no_links=no_links,
            icon=icon,
        )
    elif _check_file_ext(path, ".zip"):
        info = install_zip(
            path,
            keep_source=keep_source,
            untrusted=untrusted,
            provider=provider,
            owner=owner,
            repo=repo,
            tag=tag,
            links=links,
            no_links=no_links,
            icon=icon,
        )
    elif _check_file_ext(path, ".whl"):
        info = install_wheel(
            path,
            keep_source=keep_source,
            untrusted=untrusted,
            provider=provider,
            owner=owner,
            repo=repo,
            tag=tag,
            venv=venv,
        )
    elif _check_file_ext(path, ".exe"):
        info = install_windows(
            path,
            keep_source=keep_source,
            untrusted=untrusted,
            provider=provider,
            owner=owner,
            repo=repo,
            tag=tag,
            links=links,
            no_links=no_links,
            icon=icon,
        )
    elif _check_file_ext(path, [".appimage", ".AppImage"]):
        info = install_appimage(
            path,
            untrusted=untrusted,
            provider=provider,
            owner=owner,
            repo=repo,
            tag=tag,
            links=links,
            no_links=no_links,
            icon=icon,
        )
    elif _check_file_ext(path, ".app") and path.is_dir():
        info = install_app_bundle(path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    elif _is_bare_source(path):
        info = install_executable(
            path,
            untrusted=untrusted,
            provider=provider,
            owner=owner,
            repo=repo,
            tag=tag,
            links=links,
            no_links=no_links,
            icon=icon,
            ignore_platform=ignore_platform,
        )
    else:
        raise ValueError(f"Unsupported install archive: {path.name}")

    info = replace(info, verification=verification)
    if extra_notes:
        info = replace(info, notes=(*info.notes, *extra_notes))
    install_id = _record_successful_install(context, info, selection, origin)
    if install_id is None:
        raise InstallFailedError(info)
    if retain and info.kind in SWITCHABLE_KINDS:
        removed, retention_notes = _apply_retention(repo_key, keep=keep, keep_source=False)
        if removed or retention_notes:
            info = replace(info, notes=(*info.notes, *_retention_notes(repo_key, keep, removed), *retention_notes))
    return info, install_id


def _selection_requested(
    target_os: str | None,
    arch: str | None,
    ext: str | None,
    filters: Sequence[str],
) -> bool:
    return bool(target_os or arch or ext or filters)


def _check_target_selection(url: str, target: RemoteURLTarget, *, ext: str | None, requested: bool) -> None:
    """Raise for selection options a target rejects: commits, files named by URL, selector plus kind."""
    if target.kind == "commit":
        raise ValueError(
            f"Commit URLs cannot be installed: {url}. Use a repository, release, tag, or release asset URL."
        )
    names_file = target.kind in {"asset", "archive"}
    if names_file and requested:
        raise ValueError("--ext, --os, --arch, and --asset-name cannot be used with a URL that names a file")
    if not names_file and (target.ext or target.pattern) and ext:
        raise ValueError(f"--ext cannot be used with {url}: its selector already sets the asset kind")


def check_install_options(
    target: str | None = None,
    *,
    ext: str | None = None,
    filters: Sequence[str] = (),
    pipx: bool = False,
    pipx_suffix: str | None = None,
) -> None:
    """Raise ``ValueError`` with the CLI's message for install options that do not go together.

    Checks a pipx suffix without pipx and, for a release ``target`` or URL, a commit URL, selection
    options with a URL that names a file, and an asset kind next to a target selector. Nothing is
    requested from the network.
    """
    if pipx_suffix is not None and not pipx:
        raise ValueError("--suffix can only be used with --pipx")
    if target is not None:
        _check_target_selection(target, Remote.parse_target(target), ext=ext, requested=bool(ext or filters))


def _plan_url_install(
    url: str,
    *,
    target_os: str | None,
    arch: str | None,
    ext: str | None,
    filters: Sequence[str],
    update: bool,
    install_id: str | None,
    tag: str | None = None,
    prerelease: bool = False,
) -> _UrlPlan:
    target = Remote.parse_target(url)
    remote = require_release_support(target.remote, "Install from URL")
    _check_target_selection(url, target, ext=ext, requested=_selection_requested(target_os, arch, ext, filters))
    names_file = target.kind in {"asset", "archive"}
    selector_ext = None if names_file else target.ext
    pattern = target.pattern
    if install_id is not None and not update:
        raise ValueError("install_id can only be used with update=True")
    if tag is not None and not update:
        raise ValueError("tag selects the old install record and can only be used with update=True")
    ext = ext or selector_ext

    old_record: InstallRecord | None = None
    libc: str | None = None
    locked_kind: str | None = None
    user_kind = ext or (pattern_extension(pattern) if pattern else None)
    if update:
        owner, repo = remote._repo_path()
        data = load_metadata(_metadata_file())
        repo_key = make_repo_key(remote.name or "github", owner, repo)
        old_record = _carry_over_record(data, repo_key, tag=tag, install_id=install_id)
        old_kind = str(old_record.data.get("kind"))
        if old_kind != INSTALL_SYSTEM_PACKAGE:  # system packages update by download and handoff
            _check_update_kind(old_kind)  # before resolving and downloading anything
        recorded = SelectionInputs.from_record(old_record.data.get("selection"))
        prerelease = prerelease or (recorded is not None and recorded.channel == CHANNEL_PRERELEASE)
        requested = _selection_requested(target_os, arch, ext, filters) or pattern is not None
        if not requested and recorded is not None and recorded.os:
            target_os, arch, libc, ext, filters = recorded.os, recorded.arch, recorded.libc, recorded.ext, recorded.filters
            pattern = recorded.pattern
        if user_kind is None and not names_file:
            source_path = old_record.data.get("source_path")
            if old_kind == INSTALL_EXECUTABLE:  # a bare file has no extension to lock
                locked_kind = INSTALL_EXECUTABLE
            else:
                locked_kind = asset_extension(Path(str(source_path)).name) if source_path else None
            if locked_kind is not None:
                ext = locked_kind

    return _UrlPlan(
        remote=remote,
        tag=target.tag,
        filename=target.filename if target.kind == "asset" else None,
        source_archive=target.kind == "archive",
        platform=None if names_file else resolve_platform(target_os, arch, libc),
        ext=target.ext if target.kind == "archive" else ext,
        filters=tuple(filters),
        old_record=old_record,
        locked_kind=locked_kind,
        pattern=pattern,
        prerelease=prerelease,
    )


def _resolve_plan(plan: _UrlPlan) -> AssetResolution:
    return plan.remote.resolve_asset(
        plan.tag,
        plan.ext,
        platform=plan.platform,
        filters=plan.filters,
        filename=plan.filename,
        source_archive=plan.source_archive,
        install_packages=True,
        pattern=plan.pattern,
        prerelease=plan.prerelease,
    )


def resolve_install_url(
    url: str,
    *,
    target_os: str | None = None,
    arch: str | None = None,
    ext: str | None = None,
    filters: Sequence[str] = (),
    update: bool = False,
    install_id: str | None = None,
    tag: str | None = None,
    prerelease: bool = False,
    sha256: str | None = None,
    require_digest: bool | None = None,
) -> AssetResolution:
    """Resolve what :func:`install_from_url` would download, without side effects.

    Used for dry runs. Accepts the same ``url`` forms and ``prerelease`` as
    :func:`install_from_url`. With ``update=True`` the recorded selection inputs and
    channel of the installed version whose settings carry over are applied as they
    would be for a real update; ``tag`` and ``install_id`` select that version
    (default: the active one, else the most recently installed).

    For a single selected file, :attr:`AssetResolution.digest` reports the digest it would be
    verified against (``sha256``, the forge digest, or a checksum file, which is read into
    memory) and whether ``require_digest`` (``None`` reads ``REQUIRE_DIGEST``) would block it.
    The file itself is not fetched and nothing is written.

    :raises DigestConflictError: when checksum files disagree.
    :raises ChecksumFileError: when a checksum file cannot be used.
    """
    if sha256 is not None:
        parse_sha256(sha256)
    plan = _plan_url_install(
        url,
        target_os=target_os,
        arch=arch,
        ext=ext,
        filters=filters,
        update=update,
        install_id=install_id,
        tag=tag,
        prerelease=prerelease,
    )
    return plan.remote.plan_digest(_resolve_plan(plan), sha256=sha256, require_digest=require_digest)


def resolution_names(resolution: AssetResolution) -> tuple[str, ...]:
    """Return the file names a download of ``resolution`` may fetch: one, or several tied assets.

    An exact asset gives its name, a source archive its file name, and platform selection its
    candidates (none when nothing fits).
    """
    if resolution.asset is not None:
        return (resolution.asset.name,)
    if resolution.source_url is not None:
        return (ReleaseRemote._filename_from_url(resolution.source_url),)
    if resolution.selection is not None:
        return tuple(asset.name for asset in resolution.selection.candidates)
    return ()


def _expect_asset_chooser(
    plan: _UrlPlan, resolution: AssetResolution, expected: str
) -> Callable[[Sequence[AssetInfo]], AssetInfo]:
    """Return a tie chooser that picks ``expected``; raise when the resolution no longer offers it."""
    if expected not in resolution_names(resolution):
        offered = ", ".join(resolution_names(resolution)) or "no asset"
        raise ValueError(
            f"The release selection of {plan.remote.name}/{'/'.join(plan.remote._repo_path())} changed since the "
            f"check: {expected} is no longer offered ({resolution.release.tag_name} offers {offered}). Check again."
        )
    return lambda candidates: next(asset for asset in candidates if asset.name == expected)


def install_from_url(
    url: str,
    *,
    target_os: str | None = None,
    arch: str | None = None,
    ext: str | None = None,
    filters: Sequence[str] = (),
    keep_source: bool = False,
    links: Sequence[LinkSpec] | None = None,
    no_links: bool = False,
    venv: str | Path | None = None,
    pipx: bool = False,
    pipx_suffix: str | None = None,
    update: bool = False,
    install_id: str | None = None,
    choose: Callable[[Sequence[AssetInfo]], AssetInfo] | None = None,
    tag: str | None = None,
    ignore_platform: bool = False,
    prerelease: bool = False,
    choose_links: LaunchersChooser | None = None,
    expect_asset: str | None = None,
    icon: str | Path | None = None,
    sha256: str | None = None,
    require_digest: bool | None = None,
) -> DownloadInstallInfo:
    """Download a release asset into the trusted layout, then install or update it.

    :param url: a ``PROVIDER/OWNER/REPO[/TAG][/SELECTOR]`` release target (see
        :meth:`Remote.parse_target`), or a repository, ``/releases/latest``,
        ``/releases/tag/TAG``, ``/tree/TAG``, ``/releases/download/TAG/FILE``, or
        ``/archive/refs/tags/TAG.ext`` URL. A target's extension selector acts as
        ``ext`` and its pattern selector filters asset names; either conflicts with ``ext``.
    :param target_os: OS override for asset selection.
    :param arch: architecture override for asset selection.
    :param ext: asset kind that narrows selection.
    :param filters: ``--asset-name`` substrings; a ``^`` prefix excludes.
    :param update: install the release as the new version of an installed app (see
        :func:`update`: switchable kinds are installed beside the old version and become
        active); the target tag is checked before downloading, and an installed but
        inactive target suggests :func:`switch`. The selection inputs (including the
        pattern) of the version whose settings carry over are reused when no selection
        option or selector is given, and the installed asset kind (from that record's
        source file) is kept unless ``ext``, an extension selector, or a pattern ending
        in an extension is given.
    :param install_id: install record ID whose settings an update keeps.
    :param choose: callback that picks one asset when several fit; ties raise without it.
    :param tag: installed tag whose settings an update keeps (default: the active
        version, else the most recently installed).
    :param prerelease: without a tag in ``url``, include pre-releases when choosing the
        latest release. The record stores the channel (``stable`` or ``prerelease``);
        updates keep the recorded channel and ``prerelease=True`` switches it to
        ``prerelease``. Only a new install without ``prerelease`` returns it to stable.
    :param links: launchers for the installed version, as in :func:`install`; a name-only
        link ``(name, None)`` resolves among the downloaded version's executables, so
        ``[("rg", None)]`` works for every platform's asset.
    :param choose_links: asked for the launchers instead of the terminal (see :func:`install`).
    :param expect_asset: the asset name (or source archive file name) a previous
        :func:`resolve_install_url` showed. It settles a tie as ``choose`` would, and when the
        resolution no longer offers it (a new latest release, replaced assets) ``ValueError`` is
        raised before anything is downloaded.
    :param icon: icon of the Linux shortcuts, as in :func:`install`; updates without it keep an
        icon set with ``icon`` before (see :func:`update`). A wrong type, a missing absolute file,
        or ``no_links`` raises before anything is downloaded.
    :param sha256: digest the file must have; it replaces the forge digest and checksum files
        (see :meth:`ReleaseRemote.download_asset`). Updates never reuse a recorded digest.
    :param require_digest: fail before downloading when no expected digest exists; ``None``
        reads ``REQUIRE_DIGEST``.

    The install record's ``origin`` is the URL of the downloaded (or reused) asset or
    source archive, not ``url``, and its verification is the download's.

    An existing downloaded file with the expected size is reused after it is hashed again.
    When the download does not match its expected digest, :class:`DigestMismatchError` is
    raised, nothing is installed, and the notes say whether the file was removed (an unused
    download) or kept (a file of an installed version) and give a ``gitnest install -D``
    retry command with the same options. When the install fails after the download
    (including a failed pip or pipx run, which raises :class:`InstallFailedError`), the file
    is kept and the exception notes name it and a ``gitnest install`` retry command that
    repeats ``pipx``, ``pipx_suffix``, and ``venv``, and ``--sha256`` with the verified digest
    when the file was verified.

    A selected ``.deb``/``.rpm`` package or Windows installer is downloaded but not
    installed: the result carries a :class:`HandoffInfo` (``kind`` ``system_package`` or
    ``windows_installer``) with the install-and-confirm command, whose ``--origin`` keeps
    the download URL, and no install record is written. For an installer, ``command`` is a
    PowerShell line (``Start-Process -Wait`` on the installer, then ``gitnest install
    --confirm``); front ends may run the installer with their own arguments instead and
    then run ``confirm_command`` or call :func:`confirm_windows_installer`. Windows
    installers are selected only on request: ``ext`` ``.exe`` or ``.msi``, an extension or
    pattern selector, an exact asset URL, or ``assets.windows.preferred_extensions``.
    """
    if update and venv is not None:
        raise ValueError("--venv is not supported for updates")
    _check_icon_option(icon, no_links=no_links)
    if sha256 is not None:
        sha256 = parse_sha256(sha256)
    plan = _plan_url_install(
        url,
        target_os=target_os,
        arch=arch,
        ext=ext,
        filters=filters,
        update=update,
        install_id=install_id,
        tag=tag,
        prerelease=prerelease,
    )
    resolution = _resolve_plan(plan)
    if plan.old_record is not None:
        target_tag = _tag_path_segment(resolution.release.tag_name)
        data = load_metadata(_metadata_file())
        installed_target = next(
            (record for record in _repo_records(data, plan.old_record.repo_key) if record.tag == target_tag), None
        )
        if installed_target is not None:
            raise _already_installed_error(installed_target)
    # Refuse before downloading: --os/--arch or an exact URL can name a file for another machine.
    # With several candidates the download picks one, and install() checks it again.
    if resolution.asset is not None:
        candidate_names = [resolution.asset.name]
    elif resolution.selection is not None:
        candidate_names = [asset.name for asset in resolution.selection.candidates]
    else:
        candidate_names = []
    if expect_asset is not None:
        choose = _expect_asset_chooser(plan, resolution, expect_asset)
    problems = [_platform_problem(name, ignore_platform=ignore_platform) for name in candidate_names]
    if problems and all(problems):
        raise ValueError(problems[0])
    if resolution.asset is not None:
        exact_kind = syspkg.package_kind(resolution.asset.name)
        if exact_kind is not None:
            syspkg.manager_for(exact_kind)

    try:
        download = plan.remote.download_asset(
            plan.tag,
            plan.ext,
            platform=plan.platform,
            filters=plan.filters,
            filename=plan.filename,
            source_archive=plan.source_archive,
            choose=choose,
            reuse=True,
            release=resolution.release,
            install_packages=True,
            pattern=plan.pattern,
            prerelease=plan.prerelease,
            sha256=sha256,
            require_digest=require_digest,
        )
    except AssetSelectionError as exc:
        if plan.locked_kind is not None:
            exc.add_note(f"Kept installed kind {plan.locked_kind}; pass --ext to choose another kind.")
        raise
    except DigestMismatchError as exc:
        retry = _download_retry_command(
            url,
            target_os=target_os,
            arch=arch,
            ext=ext,
            filters=filters,
            keep_source=keep_source,
            links=links,
            no_links=no_links,
            venv=venv,
            pipx=pipx,
            pipx_suffix=pipx_suffix,
            update=update,
            install_id=install_id,
            tag=tag,
            ignore_platform=ignore_platform,
            prerelease=prerelease,
            icon=icon,
            sha256=sha256,
            require_digest=require_digest,
        )
        exc.add_note(f"Retry with: {_command_line(retry)}")
        raise
    inputs = replace(download.selection or SelectionInputs(), source_url=url)
    download = replace(download, selection=inputs)
    verification = download.verification
    pinned = verification.sha256 if verification is not None and verification.verified else None

    package_kind = syspkg.package_kind(download.path)
    if package_kind is not None:
        if pipx or venv is not None:
            raise ValueError("--pipx and --venv cannot install system packages")
        manager = syspkg.manager_for(package_kind)
        handoff = HandoffInfo(
            kind=INSTALL_SYSTEM_PACKAGE,
            package_manager=manager,
            command=syspkg.install_handoff_command(manager, download.path, origin=download.source_url, sha256=pinned),
            confirm_command=syspkg.confirm_install_command(download.path, origin=download.source_url, sha256=pinned),
        )
        return DownloadInstallInfo(download=download, handoff=handoff)
    if platforms.is_windows_installer_name(download.path.name):
        if pipx or venv is not None:
            raise ValueError("--pipx and --venv cannot install Windows installers")
        handoff = _installer_handoff(download.path, origin=download.source_url, sha256=pinned)
        return DownloadInstallInfo(download=download, handoff=handoff)

    try:
        result = install(
            download,
            keep_source=keep_source,
            links=links,
            no_links=no_links,
            venv=venv,
            pipx=pipx,
            pipx_suffix=pipx_suffix,
            update=update,
            install_id=plan.old_record.id if plan.old_record is not None else None,
            selection=inputs,
            origin=download.source_url,
            ignore_platform=ignore_platform,
            choose_links=choose_links,
            icon=icon,
        )
    except Exception as exc:
        if download.path.exists():
            retry = ["gitnest", "install"]
            if pipx:
                retry.append("--pipx")
                if pipx_suffix is not None:
                    retry += ["--suffix", pipx_suffix]
            if venv is not None:
                retry += ["--venv", str(venv)]
            if pinned is not None:
                retry += ["--sha256", pinned]
            exc.add_note(f"Downloaded file kept at {download.path}")
            exc.add_note(f"Retry with: {_command_line([*retry, str(download.path)])}")
        raise
    if isinstance(result, UpdateInfo):
        return DownloadInstallInfo(download=download, update=result)
    return DownloadInstallInfo(download=download, install=result)


def _download_retry_command(
    url: str,
    *,
    target_os: str | None,
    arch: str | None,
    ext: str | None,
    filters: Sequence[str],
    keep_source: bool,
    links: Sequence[LinkSpec] | None,
    no_links: bool,
    venv: str | Path | None,
    pipx: bool,
    pipx_suffix: str | None,
    update: bool,
    install_id: str | None,
    tag: str | None,
    ignore_platform: bool,
    prerelease: bool,
    icon: str | Path | None,
    sha256: str | None,
    require_digest: bool | None,
) -> list[str]:
    """Return the ``gitnest install -D`` command that repeats an :func:`install_from_url` call."""
    command = ["gitnest", "install", "-D"]
    if update:
        command.append("--update")
    for option, value in (("--os", target_os), ("--arch", arch), ("--ext", ext), ("--tag", tag), ("--id", install_id)):
        if value is not None:
            command += [option, value]
    for name in filters:
        command += ["--asset-name", name]
    if prerelease:
        command.append("--pre")
    if pipx:
        command.append("--pipx")
        if pipx_suffix is not None:
            command += ["--suffix", pipx_suffix]
    if venv is not None:
        command += ["--venv", str(venv)]
    if keep_source:
        command.append("--keep-source")
    if no_links:
        command.append("--no-links")
    for link in links or ():
        name, executable = link
        command += ["--link", name if executable is None else f"{name}:{executable}"]
    if icon is not None:
        command += ["--icon", str(icon)]
    if ignore_platform:
        command.append("--ignore-platform")
    if sha256 is not None:
        command += ["--sha256", sha256]
    if require_digest:
        command.append("--require-digest")
    return [*command, url]


def _rollback_extracted(destination: Path, extracted: Sequence[Path], *, destination_existed: bool) -> None:
    """Remove files and directories an archive install created, so the install can be retried."""
    log.debug("Removing %d extracted paths from %s after a failed install", len(extracted), destination)
    directories: set[Path] = set()
    for path in reversed(extracted):
        parent = path.parent
        while parent != destination and parent.is_relative_to(destination):
            directories.add(parent)
            parent = parent.parent
        if path.is_dir() and not path.is_symlink():
            directories.add(path)
        else:
            path.unlink(missing_ok=True)
    for directory in sorted(directories, key=lambda item: len(item.parts), reverse=True):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
    if not destination_existed and destination.is_dir() and not any(destination.iterdir()):
        destination.rmdir()


def _create_archive_launchers(
    context: _InstallContext,
    extracted: Sequence[Path],
    *,
    destination_existed: bool,
    links: Sequence[LinkSpec] | None,
    no_links: bool,
    icon: str | Path | None,
) -> _Launchers:
    try:
        return _create_launchers(
            context,
            _detect_executables(extracted),
            kind=INSTALL_ARCHIVE,
            links=links,
            no_links=no_links,
            members=extracted,
            icon=icon,
        )
    except BaseException:
        _rollback_extracted(context.destination, extracted, destination_existed=destination_existed)
        raise


def install_tar(
    source: DownloadInfo | str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    links: Sequence[LinkSpec] | None = None,
    no_links: bool = False,
    icon: str | Path | None = None,
) -> InstallInfo:
    """Extract a ``.tar``, ``.tgz``, or ``.tar.gz`` archive into its tag directory and add launchers.

    Low-level helper of :func:`install`, which validates options, checks the platform, and
    records the result; this function writes no install record. One common archive root is
    stripped; absolute paths, ``..`` members, links, devices, and existing targets are refused.
    Execute bits are kept. The archive is deleted afterwards unless ``keep_source``; on failure
    the extracted files and launchers are removed. Context arguments follow :func:`install`.

    :param links: launchers to create, as in :func:`install`; name-only links resolve among the
        executables detected in the extracted files.
    :param icon: icon of the Linux shortcuts, as in :func:`install`; without it the icon the
        archive ships for the linked executables is used, if any.
    """
    path = _install_path(source)
    context = _install_context(path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    destination = context.destination
    with tarfile.open(path, "r:*") as archive:
        tar_members = archive.getmembers()
        members: list[_ArchiveMember] = []
        for member in tar_members:
            if member.issym() or member.islnk():
                raise ValueError(f"Archive links are not supported: {member.name}")
            if not member.isdir() and not member.isfile():
                raise ValueError(f"Unsupported archive member: {member.name}")
            members.append(
                _ArchiveMember(
                    name=member.name,
                    path=_safe_member_path(member.name),
                    is_dir=member.isdir(),
                )
            )

        targets = _preflight_targets(destination, members)
        destination_existed = destination.exists()
        destination.mkdir(parents=True, exist_ok=True)
        extracted: list[Path] = []
        total = sum(member.size for member in tar_members if member.isfile() and member.name in targets)
        with ui.progress_bytes(f"Extracting {path.name}", total) as advance:
            for member in tar_members:
                target = targets.get(member.name)
                if target is None:
                    continue
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=False)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    file_obj = archive.extractfile(member)
                    if file_obj is None:
                        raise ValueError(f"Could not extract archive member: {member.name}")
                    with file_obj:
                        _copy_stream(file_obj, target, advance)
                    _copy_exec_bits(target, member.mode)
                extracted.append(target)
    log.debug("Extracted %d entries from %s into %s", len(extracted), path, destination)

    launchers = _create_archive_launchers(
        context, extracted, destination_existed=destination_existed, links=links, no_links=no_links, icon=icon
    )
    source_removed = _delete_source(path, keep_source=keep_source)
    return InstallInfo(
        source_path=path,
        destination=destination,
        extracted_paths=tuple(extracted),
        kind=INSTALL_ARCHIVE,
        executable_paths=launchers.executable_paths,
        notes=launchers.notes,
        keep_source=keep_source,
        source_removed=source_removed,
        **launchers.info_fields(),
    )


def install_zip(
    source: DownloadInfo | str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    links: Sequence[LinkSpec] | None = None,
    no_links: bool = False,
    icon: str | Path | None = None,
) -> InstallInfo:
    """Extract a ``.zip`` archive into its tag directory and add launchers.

    Same rules as :func:`install_tar`. Execute bits are kept for members written on Unix.
    Low-level helper of :func:`install`; it writes no install record.

    :param links: launchers to create, as in :func:`install_tar`.
    :param icon: icon of the Linux shortcuts, as in :func:`install_tar`.
    """
    path = _install_path(source)
    context = _install_context(path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    destination = context.destination
    with zipfile.ZipFile(path) as archive:
        zip_members = archive.infolist()
        members = [
            _ArchiveMember(
                name=member.filename,
                path=_safe_member_path(member.filename),
                is_dir=member.is_dir(),
            )
            for member in zip_members
        ]
        targets = _preflight_targets(destination, members)
        destination_existed = destination.exists()
        destination.mkdir(parents=True, exist_ok=True)
        extracted: list[Path] = []
        total = sum(member.file_size for member in zip_members if not member.is_dir() and member.filename in targets)
        with ui.progress_bytes(f"Extracting {path.name}", total) as advance:
            for member in zip_members:
                target = targets.get(member.filename)
                if target is None:
                    continue
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=False)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as file_obj:
                        _copy_stream(file_obj, target, advance)
                    if member.create_system == ZIP_UNIX_SYSTEM:
                        _copy_exec_bits(target, member.external_attr >> 16)
                extracted.append(target)
    log.debug("Extracted %d entries from %s into %s", len(extracted), path, destination)

    launchers = _create_archive_launchers(
        context, extracted, destination_existed=destination_existed, links=links, no_links=no_links, icon=icon
    )
    source_removed = _delete_source(path, keep_source=keep_source)
    return InstallInfo(
        source_path=path,
        destination=destination,
        extracted_paths=tuple(extracted),
        kind=INSTALL_ARCHIVE,
        executable_paths=launchers.executable_paths,
        notes=launchers.notes,
        keep_source=keep_source,
        source_removed=source_removed,
        **launchers.info_fields(),
    )


def install_wheel(
    path: str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    venv: str | Path | None = None,
) -> InstallInfo:
    """Install a wheel into the virtual environment ``venv`` with its ``python -m pip install``.

    ``venv`` is the environment root (the directory holding ``pyvenv.cfg``). pip's output goes
    to stderr. A failed pip run returns a result with its exit code and keeps the wheel; a
    successful one deletes the wheel unless ``keep_source``. Low-level helper of :func:`install`;
    it writes no install record.

    :raises ValueError: when ``venv`` is not given, has no ``pyvenv.cfg``, or has no Python.
    """
    source_path = Path(path).expanduser()
    context = _install_context(source_path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    python = _venv_python(venv)
    venv_root = Path(str(venv)).expanduser().absolute()
    command = [str(python), "-m", "pip", "install", str(source_path)]

    log.info("Running: %s", _command_line(command))
    try:
        process_id, exit_code = _run_process(command)
    except OSError as exc:
        return InstallInfo(
            source_path=source_path,
            destination=context.destination,
            extracted_paths=(),
            kind=INSTALL_PYTHON_WHEEL,
            notes=(f"{_command_line(command)} could not be started: {exc}",),
            keep_source=keep_source,
        )

    source_removed = False
    if exit_code == 0:
        source_removed = _delete_source(source_path, keep_source=keep_source)
        notes = (f"Wheel installed with {python}.",)
    else:
        notes = (f"{_command_line(command)} exited with code {exit_code}",)

    return InstallInfo(
        source_path=source_path,
        destination=context.destination,
        extracted_paths=(),
        kind=INSTALL_PYTHON_WHEEL,
        notes=notes,
        keep_source=keep_source,
        source_removed=source_removed,
        process_id=process_id,
        exit_code=exit_code,
        venv=venv_root,
    )


def install_pipx(
    path: str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    suffix: str | None = None,
) -> InstallInfo:
    """Install a Python app with ``pipx install [--suffix SUFFIX] SOURCE``.

    ``pipx_name`` in the result is the app name pipx reports (package name plus
    suffix), which ``pipx uninstall`` needs; ``pipx_suffix`` is kept for updates.
    """
    source_path = Path(path).expanduser()
    context = _install_context(source_path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    if not _check_file_ext(source_path, PIPX_EXTENSIONS):
        raise ValueError(f"Unsupported pipx install source: {source_path.name}")

    install_source = source_path
    extracted_paths: tuple[Path, ...] = ()
    if keep_source and _is_archive_path(source_path):
        if _check_file_ext(source_path, [".tar", ".tgz", ".tar.gz"]):
            extracted = install_tar(
                source_path,
                keep_source=True,
                untrusted=untrusted,
                provider=provider,
                owner=owner,
                repo=repo,
                tag=tag,
                no_links=True,
            )
        else:
            extracted = install_zip(
                source_path,
                keep_source=True,
                untrusted=untrusted,
                provider=provider,
                owner=owner,
                repo=repo,
                tag=tag,
                no_links=True,
            )
        install_source = extracted.destination
        extracted_paths = extracted.extracted_paths

    command = _pipx_command(install_source, suffix)
    try:
        log.debug("Running: %s", _command_line(command))
        with ui.spinner(f"Running pipx install {Path(install_source).name}"):
            process_id, exit_code, output = _run_process_output(command)
    except OSError as exc:
        return InstallInfo(
            source_path=source_path,
            destination=context.destination,
            extracted_paths=extracted_paths,
            kind=INSTALL_PIPX,
            notes=(f"{_command_line(command)} could not be started: {exc}",),
            keep_source=keep_source,
        )

    source_removed = False
    pipx_name: str | None = None
    if exit_code == 0:
        if "already installed" in output.lower():
            # pipx exits 0 without touching the existing app; recording it would let gitnest uninstall it later.
            raise ValueError(
                f"pipx did not install {source_path.name}: the app is already installed. Remove it with "
                "pipx uninstall, or pass --suffix to install a second copy."
            )
        pipx_name = _parse_pipx_name(output)
        if pipx_name is None:
            raise ValueError("Could not determine the pipx app name from pipx output")
        source_removed = _delete_source(source_path, keep_source=keep_source)
        notes = (f"pipx installed {pipx_name} from {install_source}.",)
    else:
        notes = (f"{_command_line(command)} exited with code {exit_code}",)

    return InstallInfo(
        source_path=source_path,
        destination=context.destination,
        extracted_paths=extracted_paths,
        kind=INSTALL_PIPX,
        notes=notes,
        keep_source=keep_source,
        source_removed=source_removed,
        process_id=process_id,
        exit_code=exit_code,
        pipx_name=pipx_name,
        pipx_suffix=suffix,
    )


def install_windows(
    path: str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    links: Sequence[LinkSpec] | None = None,
    no_links: bool = False,
    icon: str | Path | None = None,
) -> InstallInfo:
    """Install a standalone Windows ``.exe``: move it into its tag directory and add launchers.

    Low-level helper of :func:`install`; it writes no install record. Windows installers
    (see :func:`gitnest.platforms.is_windows_installer_name`) are never run: they raise
    ``ValueError`` carrying the handoff command, as :func:`install` does.

    :param links: launchers for the executable, as in :func:`install`; a name-only link always
        runs that executable.
    :param icon: icon of the Linux shortcuts of the executable (Wine), as in :func:`install`.
    :raises ValueError: for a Windows installer.
    """
    source_path = Path(path).expanduser()
    if platforms.is_windows_installer_name(source_path.name):
        raise _local_installer_error(
            _install_path(source_path), untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag
        )
    context = _install_context(source_path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    destination = context.destination
    executable_path = source_path
    source_removed = False
    if not _is_relative_to(source_path, destination):
        destination.mkdir(parents=True, exist_ok=True)
        executable_path = destination / _path_segment(source_path.name, "filename")
        if executable_path.exists():
            raise _install_target_exists(executable_path)
        move(str(source_path), str(executable_path))
        source_removed = True
    executable_path = executable_path.resolve(strict=False)
    launchers = _create_launchers(
        context,
        (executable_path,),
        kind=INSTALL_WINDOWS_EXECUTABLE,
        links=links,
        no_links=no_links,
        icon=icon,
    )
    return InstallInfo(
        source_path=source_path,
        destination=destination,
        extracted_paths=(),
        kind=INSTALL_WINDOWS_EXECUTABLE,
        executable_paths=(executable_path,),
        notes=("Windows executable classified only.", *launchers.notes),
        keep_source=keep_source,
        source_removed=source_removed,
        **launchers.info_fields(),
    )


def install_appimage(
    path: str | Path,
    *,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    links: Sequence[LinkSpec] | None = None,
    no_links: bool = False,
    icon: str | Path | None = None,
) -> InstallInfo:
    """Keep an AppImage in its tag directory (moving it there if needed), make it executable, add launchers.

    Low-level helper of :func:`install`; it writes no install record. On Linux, when launchers are
    created, the AppImage's root desktop entry and icon are read by running its runtime with
    ``--appimage-extract`` (the app itself does not start); the icon is copied to
    ``DESTINATION/.gitnest-icon.EXT``. A failed read becomes a note.

    :param links: launchers to create, as in :func:`install`; a name-only link always runs the
        AppImage, so ``[("joplin", None)]`` links a versioned ``Joplin-3.7.24.AppImage``.
    :param icon: icon of the Linux shortcuts instead of the AppImage's own, as in :func:`install`.
    """
    source_path = Path(path).expanduser()
    context = _install_context(source_path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    destination = context.destination
    destination.mkdir(parents=True, exist_ok=True)
    source_removed = False
    if _is_relative_to(source_path, destination):
        installed_path = source_path
    else:
        installed_path = destination / _path_segment(source_path.name, "filename")
        if installed_path.exists():
            raise _install_target_exists(installed_path)
        move(str(source_path), str(installed_path))
        source_removed = True

    installed_path = installed_path.resolve(strict=False)
    installed_path.chmod(installed_path.stat().st_mode | 0o111)
    launchers = _create_launchers(
        context,
        (installed_path,),
        kind=INSTALL_APPIMAGE,
        links=links,
        no_links=no_links,
        icon=icon,
    )
    return InstallInfo(
        source_path=source_path,
        destination=destination,
        extracted_paths=(installed_path,),
        kind=INSTALL_APPIMAGE,
        executable_paths=(installed_path,),
        notes=("AppImage marked executable.", *launchers.notes),
        source_removed=source_removed,
        **launchers.info_fields(),
    )


def install_executable(
    path: str | Path,
    *,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    links: Sequence[LinkSpec] | None = None,
    no_links: bool = False,
    icon: str | Path | None = None,
    ignore_platform: bool = False,
) -> InstallInfo:
    """Keep a bare executable in its tag directory (moving it there if needed), make it executable, add launchers.

    Low-level helper of :func:`install`; it writes no install record. A bare executable is a native
    program published as one file without an extension (see :func:`gitnest.platforms.is_bare_name`),
    such as ``asciinema-x86_64-unknown-linux-gnu``. Before anything moves, the file must be a program
    for this machine: an ELF file on Linux or a Mach-O file (single or universal) on macOS, built for
    an architecture the host runs (natively, x86_64 under Rosetta, or 32-bit x86 on x86_64 Linux).
    Bare executables are command-line programs, so they get launchers but no user-menu shortcuts.

    :param links: launchers to create, as in :func:`install`; a name-only link always runs the
        file, so ``[("asciinema", None)]`` links ``asciinema-x86_64-unknown-linux-gnu``.
    :param icon: accepted for symmetry with :func:`install`; without shortcuts it is not used, and a
        note says so.
    :param ignore_platform: skip the architecture part of the check; the file must still be an
        ELF (Linux) or Mach-O (macOS) program.
    :raises ValueError: when the file is not a native program for this machine.
    """
    source_path = Path(path).expanduser()
    context = _install_context(source_path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    _check_native_program(source_path, ignore_platform=ignore_platform)
    destination = context.destination
    destination.mkdir(parents=True, exist_ok=True)
    source_removed = False
    if _is_relative_to(source_path, destination):
        installed_path = source_path
    else:
        installed_path = destination / _path_segment(source_path.name, "filename")
        if installed_path.exists():
            raise _install_target_exists(installed_path)
        move(str(source_path), str(installed_path))
        source_removed = True

    installed_path = installed_path.resolve(strict=False)
    installed_path.chmod(installed_path.stat().st_mode | 0o111)
    launchers = _create_launchers(
        context,
        (installed_path,),
        kind=INSTALL_EXECUTABLE,
        links=links,
        no_links=no_links,
        icon=icon,
    )
    return InstallInfo(
        source_path=source_path,
        destination=destination,
        extracted_paths=(installed_path,),
        kind=INSTALL_EXECUTABLE,
        executable_paths=(installed_path,),
        notes=("Executable file marked executable.", *launchers.notes),
        source_removed=source_removed,
        **launchers.info_fields(),
    )


def install_app_bundle(
    path: str | Path,
    *,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> InstallInfo:
    """Classify a macOS ``.app`` directory without copying, registering, or adding launchers.

    :raises ValueError: when ``path`` is not a directory.
    """
    source_path = Path(path).expanduser()
    destination = _install_destination(source_path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    if not source_path.is_dir():
        raise ValueError(f"App bundle must be a directory: {source_path}")
    return InstallInfo(
        source_path=source_path,
        destination=destination,
        extracted_paths=(source_path,),
        kind=INSTALL_APP_BUNDLE,
        notes=("App bundle classified only; no copy or shortcut was created.",),
    )


def confirm_system_package(
    source: DownloadInfo | str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    origin: str | None = None,
    sha256: str | None = None,
    require_digest: bool | None = None,
) -> InstallInfo:
    """Record a ``.deb``/``.rpm`` package that the system package manager installed.

    Reads the package name and version from ``source`` and succeeds only when the
    system package database has exactly that version installed. The source context
    follows the same trusted-layout and ``untrusted`` (``provider``, ``owner``,
    ``repo``, ``tag``) rules as :func:`install`.
    An earlier ``system_package`` record of the same repository and package name is
    replaced (its directory is removed unless ``keep_source`` or shared), and the
    package file is removed unless ``keep_source``. The system package itself is
    never touched. ``origin`` is stored on the record as in :func:`install`.

    The package file is hashed before anything changes: with ``sha256`` (the confirm command of
    a handoff carries the digest the download was verified against) the record is ``verified``
    with source ``user``, else ``unverified``; ``require_digest`` refuses a file without
    ``sha256`` (see :func:`install`).

    :raises ValueError: when ``source`` is not a package, the version is not installed,
        or ``origin`` is empty.
    :raises DigestMismatchError: when the file does not match ``sha256``; nothing is recorded.
    """
    path = _install_path(source)
    _check_origin(origin)
    kind = syspkg.package_kind(path)
    if kind is None:
        raise ValueError(f"--confirm requires a .deb or .rpm package: {path.name}")
    if not path.is_file():
        raise FileNotFoundError(path)
    context = _install_context(path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    verification = _local_verification(
        path, sha256=sha256, require_digest=require_digest, preset=_download_verification(source)
    )
    manager = syspkg.manager_for(kind)
    package = syspkg.read_package(path)
    installed = syspkg.installed_versions(package.name, kind)
    if package.version not in installed:
        state = f"installed: {', '.join(installed)}" if installed else "not installed"
        raise ValueError(
            f"Package {package.name} {package.version} is not installed ({state}). "
            f"Run: {syspkg.install_command(manager, path)}"
        )

    notes = [f"Confirmed {manager} package {package.name} {package.version}."]
    notes += _replace_confirmed_records(
        context,
        lambda record: record.data.get("kind") == INSTALL_SYSTEM_PACKAGE
        and record.data.get("package_name") == package.name,
        keep_source=keep_source,
    )

    info = InstallInfo(
        source_path=path,
        destination=context.destination,
        extracted_paths=(),
        kind=INSTALL_SYSTEM_PACKAGE,
        notes=tuple(notes),
        keep_source=keep_source,
        source_removed=_delete_source(path, keep_source=keep_source),
        package_name=package.name,
        package_version=package.version,
        package_manager=manager,
        verification=verification,
    )
    _record_successful_install(context, info, SelectionInputs(ext=kind), origin)
    return info


def _replace_confirmed_records(
    context: _InstallContext, replaces: Callable[[InstallRecord], bool], *, keep_source: bool
) -> list[str]:
    """Delete the repository's records that a confirmed install replaces, and their directories.

    A directory is kept with ``keep_source``, when it is the new install's directory, or when
    another record still uses it. Returns one note per replaced record.
    """
    data = load_metadata(_metadata_file())
    repo_key = make_repo_key(context.provider, context.owner, context.repo)
    replaced = [record for record in installed_records(data) if record.repo_key == repo_key and replaces(record)]
    notes: list[str] = []
    for record in replaced:
        delete_install_record(data, repo_key, record.id)
        notes.append(f"Replaced install record {record.id}.")
    if replaced:
        save_metadata(data, _metadata_file())
        remaining_destinations = {record.destination for record in installed_records(data)}
        for record in replaced:
            if (
                not keep_source
                and record.destination != context.destination
                and record.destination not in remaining_destinations
            ):
                _remove_paths((record.destination,))
    return notes


def _is_windows_host() -> bool:
    return sys.platform == "win32"


def _command_line(command: Sequence[str]) -> str:
    """Return ``command`` as shown in messages: a PowerShell line on Windows, a POSIX shell line elsewhere."""
    return installers.command_line(command, powershell=_is_windows_host())


UNVERIFIED_INSTALLER_NOTE = "Recorded on acknowledgment; the install was not verified."


def confirm_windows_installer(
    source: DownloadInfo | str | Path,
    *,
    program: str | None = None,
    keep_source: bool = False,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    origin: str | None = None,
    sha256: str | None = None,
    require_digest: bool | None = None,
) -> InstallInfo:
    """Record a Windows installer that the user or a front end ran.

    gitnest never runs installers: :func:`install_from_url` hands them off with a PowerShell
    command that runs the installer, waits, and then calls ``gitnest install --confirm``. Front
    ends may run the installer with their own arguments (silent switches, time limits) and then
    call this function. It works only on Windows.

    Without ``program`` the caller's acknowledgment is recorded as is: the ``windows_installer``
    record has ``verified: false`` and a note saying the install was not verified. With
    ``program``, Windows' installed programs (per user and per machine, from the uninstall
    registry keys) must include one whose name contains ``program``, ignoring case; the matches
    are recorded in ``programs`` (name and version) with ``verified: true``. Pick a distinctive
    name: ``code`` matches many programs.

    Every earlier ``windows_installer`` record of the same repository is replaced (its directory
    is removed unless ``keep_source`` or shared), and the installer file is removed unless
    ``keep_source``. The source context follows the trusted-layout and ``untrusted``
    (``provider``, ``owner``, ``repo``, ``tag``) rules of :func:`install`; ``origin`` is stored as
    in :func:`install`. The installed program itself is never touched; uninstalling the record
    notes that the program must be removed from Windows Settings.

    ``sha256`` and ``require_digest`` verify the installer file before anything changes, as in
    :func:`confirm_system_package`.

    :raises ValueError: when ``source`` is not a Windows installer, gitnest does not run on
        Windows, no installed program matches ``program``, or ``program`` or ``origin`` is empty.
    :raises FileNotFoundError: when ``source`` does not exist.
    :raises DigestMismatchError: when the file does not match ``sha256``; nothing is recorded.
    """
    path = _install_path(source)
    _check_origin(origin)
    if not platforms.is_windows_installer_name(path.name):
        raise ValueError(f"{path.name} is not a Windows installer (.msi, or .exe named setup, installer, or install)")
    if program is not None and not program.strip():
        raise ValueError("The program name cannot be empty; pass part of the name Windows lists, or omit --program")
    if not _is_windows_host():
        raise ValueError("Windows installers can be confirmed only on Windows")
    if not path.is_file():
        raise FileNotFoundError(path)
    context = _install_context(path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    verification = _local_verification(
        path, sha256=sha256, require_digest=require_digest, preset=_download_verification(source)
    )

    matches: tuple[InstalledProgram, ...] = ()
    if program is not None:
        needle = program.strip().casefold()
        matches = tuple(item for item in _installed_programs() if needle in item.name.casefold())
        if not matches:
            raise ValueError(
                f"No installed program matches {program.strip()!r}: the installer may have failed or been "
                "cancelled. Check the name in Windows Settings > Apps, or confirm without --program."
            )
        listed = ", ".join(f"{item.name} {item.version}" if item.version else item.name for item in matches)
        notes = [f"Verified installed program: {listed}."]
    else:
        notes = [UNVERIFIED_INSTALLER_NOTE]
    notes += _replace_confirmed_records(
        context, lambda record: record.data.get("kind") == INSTALL_WINDOWS_INSTALLER, keep_source=keep_source
    )

    info = InstallInfo(
        source_path=path,
        destination=context.destination,
        extracted_paths=(),
        kind=INSTALL_WINDOWS_INSTALLER,
        notes=tuple(notes),
        keep_source=keep_source,
        source_removed=_delete_source(path, keep_source=keep_source),
        success_verified=bool(matches),
        verified=bool(matches),
        programs=matches,
        verification=verification,
    )
    _record_successful_install(context, info, SelectionInputs(ext=asset_extension(path.name)), origin)
    return info
