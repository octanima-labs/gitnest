from __future__ import annotations

import logging
import os
import re
import shlex
import tarfile
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from shutil import move, rmtree
import subprocess
import sys
from typing import IO, Any

from packaging.utils import InvalidWheelFilename, parse_wheel_filename

from .config import CONF, app_dir as config_app_dir, bin_dir as config_bin_dir
from .metadata import (
    METADATA_FILENAME,
    InstallMetadata,
    InstallRecord,
    delete_install_record,
    installed_records,
    load_metadata,
    make_repo_key,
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
    check_owner,
    format_target,
    owner_from_dir,
    path_segment,
    providers,
    release_dir,
    require_release_support,
    tag_dir_name,
)
from . import platforms, syspkg, ui

log = logging.getLogger(__name__)

INSTALL_ARCHIVE = "archive"
INSTALL_WINDOWS_EXECUTABLE = "windows_executable"
INSTALL_WINDOWS_INSTALLER = "windows_installer"
INSTALL_APPIMAGE = "appimage"
INSTALL_APP_BUNDLE = "app_bundle"
INSTALL_PYTHON_WHEEL = "python_wheel"
INSTALL_PIPX = "pipx"
INSTALL_SYSTEM_PACKAGE = "system_package"
INSTALLER_NAME_MARKERS = ("setup", "installer", "install")
WINDOWS_EXECUTABLE_SUFFIXES = {".exe", ".bat", ".cmd", ".ps1"}
PIPX_EXTENSIONS = [".tar", ".tgz", ".tar.gz", ".zip", ".whl"]
EXTRACT_CHUNK_SIZE = 1024 * 1024
STDERR_FD = 2  # the process-level stderr; sys.stderr may be a wrapper without a file descriptor
ZIP_UNIX_SYSTEM = 3  # ZipInfo.create_system for Unix: the high 16 bits of external_attr hold st_mode


@dataclass(frozen=True)
class InstallInfo:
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
    verified_paths: tuple[Path, ...] = ()
    installed_programs: tuple[str, ...] = ()
    pipx_name: str | None = None
    """The pipx app (venv) name: the package name plus ``pipx_suffix``, as pipx reports it."""
    pipx_suffix: str | None = None
    package_name: str | None = None
    package_version: str | None = None
    package_manager: str | None = None
    venv: Path | None = None
    """Virtual environment root of a ``python_wheel`` install."""


@dataclass(frozen=True)
class UninstallInfo:
    name: str
    provider: str
    owner: str
    repo: str
    tag: str
    install_id: str
    destination: Path
    keep_source: bool = False
    removed_paths: tuple[Path, ...] = ()
    kept_paths: tuple[Path, ...] = ()
    missing_paths: tuple[Path, ...] = ()
    pipx_name: str | None = None
    pipx_process_id: int | None = None
    pipx_exit_code: int | None = None
    metadata_removed: bool = False
    notes: tuple[str, ...] = ()
    handoff: HandoffInfo | None = None
    """For a ``system_package`` record without ``confirm``: the package and the remove-and-confirm
    commands; the record is kept and ``metadata_removed`` is false. ``None`` otherwise."""


@dataclass(frozen=True)
class UpdateInfo:
    provider: str
    owner: str
    repo: str
    old_tag: str
    new_tag: str
    old_install_id: str
    uninstall: UninstallInfo
    install: InstallInfo
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ListItemInfo:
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


@dataclass(frozen=True)
class DownloadInstallInfo:
    """Result of :func:`install_from_url`: the download plus the install, update, or handoff."""

    download: DownloadInfo
    install: InstallInfo | None = None
    update: UpdateInfo | None = None
    handoff: HandoffInfo | None = None


@dataclass(frozen=True)
class HandoffInfo:
    """A system package install or removal left to the user or the calling program.

    Run ``command`` to install (or remove) the package and then confirm, or run the
    privileged step with your own tooling and then ``confirm_command`` alone. All
    fields belong to the CLI ``--yaml`` contract.
    """

    package_manager: str
    """``apt``, ``dnf``, or ``zypper``."""
    command: str
    """The package manager step joined with ``&&`` to ``confirm_command``."""
    confirm_command: str
    """The ``gtr install --confirm`` or ``gtr uninstall --confirm`` command alone."""
    package_name: str | None = None
    """The recorded package name; set for uninstall handoffs, ``None`` for install handoffs."""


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
    name: str
    path: Path | None
    items: tuple[ListItemInfo, ...]


@dataclass(frozen=True)
class RepoListInfo:
    owner: str
    name: str
    tags: tuple[TagListInfo, ...]


@dataclass(frozen=True)
class OwnerListInfo:
    name: str
    repos: tuple[RepoListInfo, ...]


@dataclass(frozen=True)
class ProviderListInfo:
    name: str
    owners: tuple[OwnerListInfo, ...]


@dataclass(frozen=True)
class AppListInfo:
    """Apps grouped by provider, owner, repository, and tag."""

    app_dir: Path
    installed_only: bool
    providers: tuple[ProviderListInfo, ...]


@dataclass(frozen=True)
class EnsurePathInfo:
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
    executable: str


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
    if path.name.lower().endswith(".msi"):
        return INSTALL_WINDOWS_INSTALLER
    name = path.stem.lower()
    if any(marker in name for marker in INSTALLER_NAME_MARKERS):
        return INSTALL_WINDOWS_INSTALLER
    return INSTALL_WINDOWS_EXECUTABLE


def _delete_source(path: Path, *, keep_source: bool) -> bool:
    if keep_source:
        return False
    path.unlink()
    log.debug("Removed source %s", path)
    return True


def _run_installer(command: list[str]) -> tuple[int, int]:
    process = subprocess.Popen(command)
    return process.pid, process.wait()


def _run_process(command: list[str]) -> tuple[int, int]:
    """Run ``command`` with its stdout streamed to stderr.

    Progress stays visible, while gtr's own stdout (for example ``--yaml``) stays parseable.
    """
    process = subprocess.Popen(command, stdout=STDERR_FD)
    return process.pid, process.wait()


def _run_process_output(command: list[str]) -> tuple[int, int, str]:
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdout, stderr = process.communicate()
    return process.pid, process.returncode, f"{stdout or ''}{stderr or ''}"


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
    if info.kind == INSTALL_WINDOWS_INSTALLER:
        return info.exit_code == 0 and info.success_verified
    if info.kind in {INSTALL_PYTHON_WHEEL, INSTALL_PIPX}:
        return info.exit_code == 0
    return True


def _record_successful_install(
    context: _InstallContext,
    info: InstallInfo,
    selection: SelectionInputs | None = None,
    origin: str | None = None,
) -> None:
    if not _install_succeeded(info):
        return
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
            verified_paths=info.verified_paths,
            installed_programs=info.installed_programs,
            selection=selection.as_record() if selection is not None else None,
            package_name=info.package_name,
            package_version=info.package_version,
            package_manager=info.package_manager,
            origin=origin,
        ),
        path=metadata_file,
    )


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
        f"{name} is {reason}, not for this machine ({host}). Use gtr download for files meant for "
        "other platforms, or pass --ignore-platform to install it anyway (for example under Wine or emulation)."
    )


UPDATABLE_KINDS = frozenset({INSTALL_ARCHIVE, INSTALL_APPIMAGE, INSTALL_WINDOWS_EXECUTABLE, INSTALL_PIPX})


def _check_update_kind(kind: str) -> None:
    """Raise for installed record kinds that :func:`update` cannot replace."""
    if kind in UPDATABLE_KINDS:
        return
    if kind == INSTALL_PYTHON_WHEEL:
        raise ValueError(
            "Wheels installed with --venv cannot be updated: install the new wheel with "
            "gtr install --venv PATH, then remove the old record with gtr uninstall --tag OLD_TAG."
        )
    raise ValueError(f"Unsupported installed record for update: {kind}")


def _check_platform(name: str, *, ignore_platform: bool) -> None:
    problem = _platform_problem(name, ignore_platform=ignore_platform)
    if problem is not None:
        raise ValueError(problem)


def _record_paths(record: InstallRecord, key: str) -> tuple[Path, ...]:
    values = record.data.get(key, [])
    if values is None:
        return ()
    if not isinstance(values, list):
        raise ValueError(f"Invalid gtr metadata path list: {key}")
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


def _select_uninstall_record(records: Sequence[InstallRecord]) -> InstallRecord:
    if len(records) == 1:
        return records[0]
    if not sys.stdin.isatty():
        raise _selection_error(records)

    selection = ui.choose("Select install record to uninstall:", [_record_choice(record) for record in records])
    try:
        selected = int(selection)
    except ValueError as exc:
        raise ValueError(f"Invalid install record selection: {selection}") from exc
    if selected < 1 or selected > len(records):
        raise ValueError(f"Install record selection out of range: {selected}")
    return records[selected - 1]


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
    """Tell how to remove a wheel's package from its venv; gtr leaves venv contents alone.

    The venv may have had the package (or depend on it) before gtr installed the wheel.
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
            f"gtr does not remove packages from virtual environments: {package} is still installed. "
            f"Remove it with VENV/bin/python -m pip uninstall {package}."
        )
    python = Path(venv) / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    return (
        f"gtr does not remove packages from virtual environments: {package} is still installed in {venv}. "
        f"Remove it with {shlex.quote(str(python))} -m pip uninstall {package}."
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
            ),
        )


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
    """
    app_dir = _app_dir()
    groups: _ListGroups = {}
    if not installed:
        _scan_downloads(groups, app_dir)
    data = load_metadata(_metadata_file())
    _scan_installs(groups, data)
    return _list_info_from_groups(app_dir, installed, groups)


def _registry_string(key: Any, name: str, registry: Any) -> str | None:
    try:
        value, _value_type = registry.QueryValueEx(key, name)
    except OSError:
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _installed_program_signature(key: Any, registry: Any) -> str | None:
    display_name = _registry_string(key, "DisplayName", registry)
    if display_name is None:
        return None
    parts = [display_name]
    for value_name in ("DisplayVersion", "Publisher", "InstallLocation"):
        value = _registry_string(key, value_name, registry)
        if value is not None:
            parts.append(value)
    return " | ".join(parts)


def _snapshot_installed_programs() -> set[str]:
    if sys.platform != "win32":
        return set()
    try:
        import winreg
    except ImportError:
        return set()

    uninstall_paths = (
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
        r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
    )
    programs: set[str] = set()
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for uninstall_path in uninstall_paths:
            try:
                root_key = winreg.OpenKey(root, uninstall_path)
            except OSError:
                continue
            with root_key:
                try:
                    subkey_count = winreg.QueryInfoKey(root_key)[0]
                except OSError:
                    continue
                for index in range(subkey_count):
                    try:
                        subkey_name = winreg.EnumKey(root_key, index)
                        app_key = winreg.OpenKey(root_key, subkey_name)
                    except OSError:
                        continue
                    with app_key:
                        signature = _installed_program_signature(app_key, winreg)
                    if signature is not None:
                        programs.add(signature)
    return programs


def _resolve_expected_paths(
    destination: Path,
    expected_paths: Sequence[str | Path] | None,
) -> tuple[Path, ...]:
    if expected_paths is None:
        return ()
    resolved: list[Path] = []
    for expected_path in expected_paths:
        path = Path(expected_path).expanduser()
        if not path.is_absolute():
            path = destination / path
        resolved.append(path)
    return tuple(resolved)


def _verified_expected_paths(expected_paths: Sequence[Path]) -> tuple[Path, ...]:
    return tuple(path for path in expected_paths if path.exists())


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


def _link_spec(link: tuple[str, str]) -> _ShortcutSpec:
    name, executable = link
    if not name or not executable:
        raise ValueError("Link must use name:PATH with non-empty name and path")
    return _ShortcutSpec(name=_path_segment(name, "name"), executable=executable)


def _resolve_links(
    destination: Path,
    links: Sequence[tuple[str, str]],
) -> tuple[tuple[str, Path], ...]:
    resolved: list[tuple[str, Path]] = []
    for link in links:
        spec = _link_spec(link)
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
    links: Sequence[tuple[str, str]] | None,
    no_links: bool,
) -> tuple[tuple[str, Path], ...]:
    if links is not None:
        return _resolve_links(destination, links)
    if no_links or not candidates or not sys.stdin.isatty():
        return ()

    selection = ui.choose(
        f"Select executables for launchers in {_bin_dir()} and user-menu shortcuts (Enter for none):",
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
                validate=lambda name: _launcher_name_problem(name, names),
            )
        )
    return tuple(zip(names, selected, strict=True))


def _launcher_name_problem(name: str, chosen: Sequence[str]) -> str | None:
    """Return why ``name`` cannot name a new launcher, or ``None`` when it can."""
    try:
        _path_segment(name, "launcher name")
    except ValueError:
        return f"{name!r} is not a valid launcher name: use one file name without path separators."
    if name in chosen:
        return f"Launcher name {name} is already chosen for another executable."
    for path in _launcher_targets((name,)):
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


def _write_command(path: Path, target: Path, *, windows: bool) -> None:
    if path.exists():
        raise _launcher_conflict(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if windows:
        path.write_text(f'@echo off\r\n"{target}" %*\r\n')
        return
    path.write_text(f'#!/bin/sh\nexec "{target}" "$@"\n')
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
        return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "GTR" / f"{name}.cmd"
    if sys.platform == "darwin":
        return Path.home() / "Applications" / f"{name}.command"
    return Path.home() / ".local" / "share" / "applications" / f"gtr-{name}.desktop"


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


def _create_shortcut(name: str, target: Path) -> Path:
    shortcut = _shortcut_path(name)
    if shortcut.exists() or shortcut.is_symlink():
        raise _launcher_conflict(shortcut)
    shortcut.parent.mkdir(parents=True, exist_ok=True)

    if sys.platform == "win32":
        _write_command(shortcut, target, windows=True)
    elif sys.platform == "darwin":
        _write_command(shortcut, target, windows=False)
    else:
        shortcut.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={name}\n"
            f"Exec={_desktop_exec_value(target)}\n"
            "Terminal=false\n"
            "Categories=Utility;\n"
        )
    return shortcut


def _path_taken(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _install_target_exists(path: Path) -> FileExistsError:
    return FileExistsError(
        f"Install target already exists: {path}. This tag may already be installed (see gtr list "
        "--installed): uninstall it or remove the file, then retry."
    )


def _launcher_conflict(path: Path) -> FileExistsError:
    return FileExistsError(
        f"Launcher path already exists: {path}. Use --link NAME:PATH to choose another name, "
        "or --no-links to skip launchers."
    )


def _launcher_targets(names: Iterable[str]) -> tuple[Path, ...]:
    """Return every launcher and shortcut path that the given launcher names would create."""
    return tuple(path for name in names for path in (_launcher_path(name), _shortcut_path(name)))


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
    """Return whether ``path`` is a gtr launcher or shortcut for files in ``destination``.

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


def _create_launchers(
    context: _InstallContext,
    candidates: Sequence[Path],
    *,
    links: Sequence[tuple[str, str]] | None,
    no_links: bool,
) -> tuple[tuple[Path, ...], tuple[Path, ...], tuple[Path, ...]]:
    """Create launchers and shortcuts for the selected executables, or none at all.

    Every path is checked first, so a taken name fails without creating anything; a later
    failure removes the launchers created so far.
    """
    selected = _select_links(
        context.destination,
        candidates,
        repo=context.repo,
        links=links,
        no_links=no_links,
    )
    if not selected:
        return (), (), ()
    _check_launcher_paths(_launcher_targets(name for name, _target in selected))

    executable_paths: list[Path] = []
    link_paths: list[Path] = []
    shortcut_paths: list[Path] = []
    try:
        for launcher_name, target in selected:
            target = target.resolve(strict=False)
            _make_executable(target)
            executable_paths.append(target)
            link_paths.append(_create_bin_link(launcher_name, target))
            shortcut_paths.append(_create_shortcut(launcher_name, target))
            log.debug("Created launcher %s and shortcut %s for %s", link_paths[-1], shortcut_paths[-1], target)
    except BaseException:
        log.debug("Removing launchers created before the failure")
        _remove_paths((*link_paths, *shortcut_paths))
        raise
    return tuple(executable_paths), tuple(link_paths), tuple(shortcut_paths)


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
    line = f"# Added by gtr ensurepath\nexport PATH=\"$PATH\":{shlex.quote(str(target))}\n"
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
        "# Added by gtr ensurepath\n"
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
    else ``~/.local/bin`` (see :func:`gtr.config.bin_dir`).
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
) -> ValueError:
    kind = syspkg.package_kind(path) or ""
    try:
        manager = syspkg.manager_for(kind)
    except ValueError as exc:
        return ValueError(f"gtr does not install system packages, and {exc}.")
    context: str | None = None
    if untrusted:
        context = format_target(provider or "PROVIDER", owner or "OWNER", repo or "REPO", tag or "TAG")
    else:
        try:
            _install_context(path)
        except ValueError:
            context = "PROVIDER/OWNER/REPO/TAG"
    command = syspkg.install_handoff_command(manager, path, context)
    return ValueError(f"gtr does not install system packages. Run:\n  {command}")


def _system_package_uninstall_check(
    record: InstallRecord,
    *,
    name: str,
    keep_source: bool,
    confirm: bool,
) -> UninstallInfo | None:
    """Return the uninstall handoff, or ``None`` when a confirmed removal may proceed."""
    manager = str(record.data.get("package_manager") or "")
    package = str(record.data.get("package_name") or "")
    if manager not in syspkg.MANAGER_KINDS or not package:
        raise ValueError(f"System package record {record.id} lacks package details")
    if not confirm:
        command = syspkg.uninstall_handoff_command(manager, package, record.repo_key, record.id)
        handoff = HandoffInfo(
            package_manager=manager,
            command=command,
            confirm_command=syspkg.confirm_uninstall_command(record.repo_key, record.id),
            package_name=package,
        )
        return UninstallInfo(
            name=name,
            provider=record.provider,
            owner=record.owner,
            repo=record.repo,
            tag=record.tag,
            install_id=record.id,
            destination=record.destination,
            keep_source=keep_source,
            metadata_removed=False,
            notes=(f"gtr does not remove system packages. Run: {command}",),
            handoff=handoff,
        )
    remaining = syspkg.installed_versions(package, syspkg.MANAGER_KINDS[manager])
    if remaining:
        raise ValueError(
            f"Package {package} is still installed ({', '.join(remaining)}); "
            f"run: {syspkg.remove_command(manager, package)}"
        )
    return None


def uninstall(
    name: str,
    *,
    keep_source: bool = False,
    tag: str | None = None,
    install_id: str | None = None,
    confirm: bool = False,
) -> UninstallInfo:
    """Remove an installed record and its recorded artifacts.

    ``name`` is a ``provider/owner/repo`` key, or an ``owner/repo`` or repository
    name that identifies a single installed repository; ambiguous names raise with
    the matching keys. ``tag`` and ``install_id`` select the record within it.

    Recorded launchers and shortcuts are removed only while they still point into
    the install's directory; others (for example replaced by another tool in the
    shared launcher directory) go to ``kept_paths`` with a note.

    Records with a ``pipx_name`` run ``pipx uninstall`` before anything else; if it
    fails (other than for an app pipx no longer has), ``RuntimeError`` is raised and
    nothing is removed.

    For ``system_package`` records, gtr never removes the package: without
    ``confirm`` it returns a :class:`HandoffInfo` in ``handoff`` (package manager,
    package name, remove-and-confirm ``command``, and ``confirm_command`` alone)
    and keeps the record; with ``confirm`` it requires the package to be gone,
    then removes the record and (unless ``keep_source``) its directory.
    """
    data = load_metadata(_metadata_file())
    matches = _matching_uninstall_records(data, name, tag=tag, install_id=install_id)
    record = _select_uninstall_record(matches)
    if record.data.get("kind") == INSTALL_SYSTEM_PACKAGE:
        handoff = _system_package_uninstall_check(record, name=name, keep_source=keep_source, confirm=confirm)
        if handoff is not None:
            return handoff
    elif confirm:
        raise ValueError("--confirm only applies to system package records; run gtr uninstall without it")
    remove_destination = _should_remove_destination(record, keep_source=keep_source)
    if remove_destination:
        other_records = [
            item
            for item in installed_records(data)
            if item.repo_key == record.repo_key
            and item.id != record.id
            and item.destination == record.destination
        ]
        if other_records:
            choices = ", ".join(item.id for item in other_records)
            raise ValueError(
                "Cannot remove shared tag directory; other install records use it: " f"{choices}"
            )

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
        notes.append("System uninstall for Windows installer records is not supported yet.")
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

    return UninstallInfo(
        name=name,
        provider=record.provider,
        owner=record.owner,
        repo=record.repo,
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
    links: Sequence[tuple[str, str]] | None = None,
    no_links: bool = False,
    pipx: bool = False,
    pipx_suffix: str | None = None,
    selection: SelectionInputs | None = None,
    origin: str | None = None,
    ignore_platform: bool = False,
) -> UpdateInfo:
    """Replace an installed record of the same repository with ``source``.

    Trusted sources take their context from ``APP_DIR/PROVIDER/OWNER/REPO/TAG/FILENAME``;
    untrusted sources need ``provider``, ``owner``, ``repo``, and ``new_tag``. ``tag``
    and ``install_id`` select the old record. ``selection`` is stored on the new
    install record (see :func:`install_from_url`). ``origin`` is the new file's origin
    (see :func:`install`); the old record's origin is never carried over.

    pipx records stay pipx installs and keep the old record's ``pipx_suffix`` unless
    ``pipx_suffix`` is given.

    A source built for another platform raises before the old install is removed,
    unless ``ignore_platform`` (see :func:`install`).

    Launcher names reused from the old record (or given in ``links``) are checked
    before the old install is removed: a name now held by a file gtr does not own
    raises ``FileExistsError`` and leaves the old install in place.
    """
    path = _install_path(source)
    _check_origin(origin)
    if untrusted:
        context = _untrusted_context(provider, owner, repo, new_tag)
    else:
        if new_tag is not None:
            raise ValueError("A new tag can only be given for untrusted updates")
        context = _install_context(path)

    data = load_metadata(_metadata_file())
    repo_key = make_repo_key(context.provider, context.owner, context.repo)
    matches = _matching_update_records(data, repo_key, tag=tag, install_id=install_id)
    old_record = _select_uninstall_record(matches)
    if any(record.repo_key == repo_key and record.tag == context.tag for record in installed_records(data)):
        raise ValueError(f"Target tag is already installed: {context.tag}")

    old_kind = str(old_record.data.get("kind"))
    if old_kind == INSTALL_SYSTEM_PACKAGE:
        raise ValueError(
            "System package records update through gtr install --update -D URL, which downloads the "
            "new package and prints the install-and-confirm command."
        )
    old_pipx_name = old_record.data.get("pipx_name")
    update_pipx = pipx or isinstance(old_pipx_name, str) and bool(old_pipx_name)
    old_pipx_suffix = old_record.data.get("pipx_suffix")
    update_pipx_suffix = pipx_suffix or (old_pipx_suffix if isinstance(old_pipx_suffix, str) else None)
    _check_update_kind(old_kind)
    _safe_update_source(path, pipx=update_pipx)
    _check_platform(path.name, ignore_platform=ignore_platform)

    notes: list[str] = []
    install_links = links
    if links is None and not no_links:
        install_links = _infer_link_specs(old_record)
        if not install_links and _record_paths(old_record, "link_paths"):
            notes.append("Could not infer old link specs; new install will not create links.")
    if install_links and not no_links and not update_pipx:
        # Fail before the old install is removed when another tool now owns a launcher name.
        _check_launcher_paths(
            _launcher_targets(_link_spec(link).name for link in install_links),
            owned=lambda launcher: _launcher_owned(launcher, old_record.destination),
        )

    removed = uninstall(
        repo_key,
        keep_source=keep_source,
        tag=old_record.tag,
        install_id=old_record.id,
    )
    installed = install(
        path,
        keep_source=keep_source,
        untrusted=untrusted,
        provider=context.provider if untrusted else None,
        owner=context.owner if untrusted else None,
        repo=context.repo if untrusted else None,
        tag=context.tag if untrusted else None,
        links=install_links,
        no_links=no_links,
        pipx=update_pipx,
        pipx_suffix=update_pipx_suffix,
        selection=selection,
        origin=origin,
        ignore_platform=ignore_platform,
    )
    if isinstance(installed, UpdateInfo):
        raise RuntimeError("Unexpected nested update result")
    return UpdateInfo(
        provider=context.provider,
        owner=context.owner,
        repo=context.repo,
        old_tag=old_record.tag,
        new_tag=context.tag,
        old_install_id=old_record.id,
        uninstall=removed,
        install=installed,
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
    links: Sequence[tuple[str, str]] | None = None,
    no_links: bool = False,
    expected_paths: Sequence[str | Path] | None = None,
    venv: str | Path | None = None,
    pipx: bool = False,
    pipx_suffix: str | None = None,
    update: bool = False,
    new_tag: str | None = None,
    install_id: str | None = None,
    selection: SelectionInputs | None = None,
    origin: str | None = None,
    ignore_platform: bool = False,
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
    """
    path = _install_path(source)
    _check_origin(origin)
    if update:
        if venv is not None or expected_paths is not None:
            raise ValueError("--venv and expected paths are not supported for updates")
        return globals()["update"](
            path,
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
        )
    if new_tag is not None or install_id is not None:
        raise ValueError("new_tag and install_id can only be used with update=True")
    _check_platform(path.name, ignore_platform=ignore_platform)
    if syspkg.package_kind(path) is not None:
        raise _local_package_error(path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    context = _install_context(path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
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
    elif _check_file_ext(path, [".exe", ".msi"]):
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
            expected_paths=expected_paths,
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
        )
    elif _check_file_ext(path, ".app") and path.is_dir():
        info = install_app_bundle(path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    else:
        raise ValueError(f"Unsupported install archive: {path.name}")

    _record_successful_install(context, info, selection, origin)
    return info


def _selection_requested(
    target_os: str | None,
    arch: str | None,
    ext: str | None,
    filters: Sequence[str],
) -> bool:
    return bool(target_os or arch or ext or filters)


def _select_update_record(
    data: dict[str, Any],
    repo_key: str,
    install_id: str | None,
    *,
    interactive: bool,
    tag: str | None = None,
) -> InstallRecord:
    matches = _matching_update_records(data, repo_key, tag=tag, install_id=install_id)
    if interactive:
        return _select_uninstall_record(matches)
    if len(matches) > 1:
        raise _selection_error(matches)
    return matches[0]


def _plan_url_install(
    url: str,
    *,
    target_os: str | None,
    arch: str | None,
    ext: str | None,
    filters: Sequence[str],
    update: bool,
    install_id: str | None,
    interactive: bool,
    tag: str | None = None,
    prerelease: bool = False,
) -> _UrlPlan:
    target = Remote.parse_target(url)
    remote = require_release_support(target.remote, "Install from URL")
    if target.kind == "commit":
        raise ValueError(
            f"Commit URLs cannot be installed: {url}. Use a repository, release, tag, or release asset URL."
        )
    names_file = target.kind in {"asset", "archive"}
    if names_file and _selection_requested(target_os, arch, ext, filters):
        raise ValueError("--ext, --os, --arch, and --asset-name cannot be used with a URL that names a file")
    selector_ext = None if names_file else target.ext
    pattern = target.pattern
    if (selector_ext or pattern) and ext:
        raise ValueError(f"--ext cannot be used with {url}: its selector already sets the asset kind")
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
        old_record = _select_update_record(data, repo_key, install_id, interactive=interactive, tag=tag)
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
) -> AssetResolution:
    """Resolve what :func:`install_from_url` would download, without side effects.

    Used for dry runs. Accepts the same ``url`` forms and ``prerelease`` as
    :func:`install_from_url`. With ``update=True`` the recorded selection inputs and
    channel of the old install are applied as they would be for a real update; ``tag``
    and ``install_id`` select the old record, and an ambiguous old record raises
    instead of prompting.
    """
    plan = _plan_url_install(
        url,
        target_os=target_os,
        arch=arch,
        ext=ext,
        filters=filters,
        update=update,
        install_id=install_id,
        interactive=False,
        tag=tag,
        prerelease=prerelease,
    )
    return _resolve_plan(plan)


def install_from_url(
    url: str,
    *,
    target_os: str | None = None,
    arch: str | None = None,
    ext: str | None = None,
    filters: Sequence[str] = (),
    keep_source: bool = False,
    links: Sequence[tuple[str, str]] | None = None,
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
) -> DownloadInstallInfo:
    """Download a GitHub release asset into the trusted layout, then install or update it.

    :param url: a ``PROVIDER/OWNER/REPO[/TAG][/SELECTOR]`` release target (see
        :meth:`Remote.parse_target`), or a repository, ``/releases/latest``,
        ``/releases/tag/TAG``, ``/tree/TAG``, ``/releases/download/TAG/FILE``, or
        ``/archive/refs/tags/TAG.ext`` URL. A target's extension selector acts as
        ``ext`` and its pattern selector filters asset names; either conflicts with ``ext``.
    :param target_os: OS override for asset selection.
    :param arch: architecture override for asset selection.
    :param ext: asset kind that narrows selection.
    :param filters: ``--asset-name`` substrings; a ``^`` prefix excludes.
    :param update: replace an installed record of the repository; the target tag is
        checked before downloading, the old record's selection inputs (including its
        pattern) are reused when no selection option or selector is given, and the
        installed asset kind (from the record's source file) is kept unless ``ext``,
        an extension selector, or a pattern ending in an extension is given.
    :param install_id: old install record ID for updates.
    :param choose: callback that picks one asset when several fit; ties raise without it.
    :param tag: old install record tag for updates.
    :param prerelease: without a tag in ``url``, include pre-releases when choosing the
        latest release. The record stores the channel (``stable`` or ``prerelease``);
        updates keep the recorded channel and ``prerelease=True`` switches it to
        ``prerelease``. Only a new install without ``prerelease`` returns it to stable.

    The install record's ``origin`` is the URL of the downloaded (or reused) asset or
    source archive, not ``url``.

    An existing downloaded file with the expected size is reused. When the install
    fails after the download, the file is kept and the exception notes name it.
    A selected ``.deb``/``.rpm`` package is downloaded but not installed: the result
    carries a :class:`HandoffInfo` with the install-and-confirm command, whose
    ``--origin`` keeps the download URL, and no install record is written.
    """
    if update and venv is not None:
        raise ValueError("--venv is not supported for updates")
    plan = _plan_url_install(
        url,
        target_os=target_os,
        arch=arch,
        ext=ext,
        filters=filters,
        update=update,
        install_id=install_id,
        interactive=sys.stdin.isatty(),
        tag=tag,
        prerelease=prerelease,
    )
    resolution = _resolve_plan(plan)
    if plan.old_record is not None:
        target_tag = _tag_path_segment(resolution.release.tag_name)
        data = load_metadata(_metadata_file())
        if any(
            record.repo_key == plan.old_record.repo_key and record.tag == target_tag
            for record in installed_records(data)
        ):
            raise ValueError(f"Target tag is already installed: {resolution.release.tag_name}")
    # Refuse before downloading: --os/--arch or an exact URL can name a file for another machine.
    # With several candidates the download picks one, and install() checks it again.
    if resolution.asset is not None:
        candidate_names = [resolution.asset.name]
    elif resolution.selection is not None:
        candidate_names = [asset.name for asset in resolution.selection.candidates]
    else:
        candidate_names = []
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
        )
    except AssetSelectionError as exc:
        if plan.locked_kind is not None:
            exc.add_note(f"Kept installed kind {plan.locked_kind}; pass --ext to choose another kind.")
        raise
    inputs = replace(download.selection or SelectionInputs(), source_url=url)
    download = replace(download, selection=inputs)

    package_kind = syspkg.package_kind(download.path)
    if package_kind is not None:
        if pipx or venv is not None:
            raise ValueError("--pipx and --venv cannot install system packages")
        manager = syspkg.manager_for(package_kind)
        handoff = HandoffInfo(
            package_manager=manager,
            command=syspkg.install_handoff_command(manager, download.path, origin=download.source_url),
            confirm_command=syspkg.confirm_install_command(download.path, origin=download.source_url),
        )
        return DownloadInstallInfo(download=download, handoff=handoff)

    try:
        result = install(
            download.path,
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
        )
    except Exception as exc:
        if download.path.exists():
            exc.add_note(f"Downloaded file kept at {download.path}")
            exc.add_note(f"Retry with: gtr install {shlex.quote(str(download.path))}")
        raise
    if isinstance(result, UpdateInfo):
        return DownloadInstallInfo(download=download, update=result)
    return DownloadInstallInfo(download=download, install=result)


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
    links: Sequence[tuple[str, str]] | None,
    no_links: bool,
) -> tuple[tuple[Path, ...], tuple[Path, ...], tuple[Path, ...]]:
    try:
        return _create_launchers(context, _detect_executables(extracted), links=links, no_links=no_links)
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
    links: Sequence[tuple[str, str]] | None = None,
    no_links: bool = False,
) -> InstallInfo:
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

    executable_paths, link_paths, shortcut_paths = _create_archive_launchers(
        context, extracted, destination_existed=destination_existed, links=links, no_links=no_links
    )
    source_removed = _delete_source(path, keep_source=keep_source)
    return InstallInfo(
        source_path=path,
        destination=destination,
        extracted_paths=tuple(extracted),
        kind=INSTALL_ARCHIVE,
        executable_paths=executable_paths,
        link_paths=link_paths,
        shortcut_paths=shortcut_paths,
        keep_source=keep_source,
        source_removed=source_removed,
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
    links: Sequence[tuple[str, str]] | None = None,
    no_links: bool = False,
) -> InstallInfo:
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

    executable_paths, link_paths, shortcut_paths = _create_archive_launchers(
        context, extracted, destination_existed=destination_existed, links=links, no_links=no_links
    )
    source_removed = _delete_source(path, keep_source=keep_source)
    return InstallInfo(
        source_path=path,
        destination=destination,
        extracted_paths=tuple(extracted),
        kind=INSTALL_ARCHIVE,
        executable_paths=executable_paths,
        link_paths=link_paths,
        shortcut_paths=shortcut_paths,
        keep_source=keep_source,
        source_removed=source_removed,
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
    source_path = Path(path).expanduser()
    context = _install_context(source_path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    python = _venv_python(venv)
    venv_root = Path(str(venv)).expanduser().absolute()
    command = [str(python), "-m", "pip", "install", str(source_path)]

    log.info("Running: %s", shlex.join(command))
    try:
        process_id, exit_code = _run_process(command)
    except OSError as exc:
        return InstallInfo(
            source_path=source_path,
            destination=context.destination,
            extracted_paths=(),
            kind=INSTALL_PYTHON_WHEEL,
            notes=(f"Wheel installer could not be started: {exc}",),
            keep_source=keep_source,
        )

    source_removed = False
    if exit_code == 0:
        source_removed = _delete_source(source_path, keep_source=keep_source)
        notes = (f"Wheel installed with {python}.",)
    else:
        notes = (f"Wheel install exited with code {exit_code}; source was kept.",)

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

    try:
        command = _pipx_command(install_source, suffix)
        log.debug("Running: %s", shlex.join(command))
        with ui.spinner(f"Running pipx install {Path(install_source).name}"):
            process_id, exit_code, output = _run_process_output(command)
    except OSError as exc:
        return InstallInfo(
            source_path=source_path,
            destination=context.destination,
            extracted_paths=extracted_paths,
            kind=INSTALL_PIPX,
            notes=(f"pipx installer could not be started: {exc}",),
            keep_source=keep_source,
        )

    source_removed = False
    pipx_name: str | None = None
    if exit_code == 0:
        if "already installed" in output.lower():
            # pipx exits 0 without touching the existing app; recording it would let gtr uninstall it later.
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
        notes = (f"pipx install exited with code {exit_code}; source was kept.",)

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
    links: Sequence[tuple[str, str]] | None = None,
    no_links: bool = False,
    expected_paths: Sequence[str | Path] | None = None,
) -> InstallInfo:
    source_path = Path(path).expanduser()
    context = _install_context(source_path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
    destination = context.destination
    kind = _windows_kind(source_path)
    if kind == INSTALL_WINDOWS_EXECUTABLE:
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
        _selected, link_paths, shortcut_paths = _create_launchers(
            context,
            (executable_path,),
            links=links,
            no_links=no_links,
        )
        return InstallInfo(
            source_path=source_path,
            destination=destination,
            extracted_paths=(),
            kind=kind,
            executable_paths=(executable_path,),
            link_paths=link_paths,
            shortcut_paths=shortcut_paths,
            notes=("Windows executable classified only.",),
            keep_source=keep_source,
            source_removed=source_removed,
        )

    if source_path.name.lower().endswith(".msi"):
        if sys.platform != "win32":
            raise RuntimeError("MSI installers can only be executed on Windows")
        command = ["msiexec", "/i", str(source_path)]
    else:
        command = [str(source_path)]

    installed_before = _snapshot_installed_programs()
    log.info("Running: %s", shlex.join(command))
    try:
        process_id, exit_code = _run_installer(command)
    except OSError as exc:
        return InstallInfo(
            source_path=source_path,
            destination=destination,
            extracted_paths=(),
            kind=kind,
            notes=(f"Installer could not be started: {exc}",),
            keep_source=keep_source,
        )

    installed_programs: tuple[str, ...] = ()
    verified_paths: tuple[Path, ...] = ()
    success_verified = False
    source_removed = False
    notes: tuple[str, ...]
    if exit_code == 0:
        installed_after = _snapshot_installed_programs()
        installed_programs = tuple(sorted(installed_after - installed_before))
        resolved_expected_paths = _resolve_expected_paths(destination, expected_paths)
        verified_paths = _verified_expected_paths(resolved_expected_paths)
        expected_paths_verified = bool(resolved_expected_paths) and len(verified_paths) == len(
            resolved_expected_paths
        )
        success_verified = bool(installed_programs) or expected_paths_verified
        if success_verified:
            source_removed = _delete_source(source_path, keep_source=keep_source)
            notes = ("Installer exited with code 0 and success was verified.",)
        else:
            notes = (
                "Installer exited with code 0, but no registry or expected-path verification "
                "succeeded; source was kept.",
            )
    else:
        notes = (f"Installer exited with code {exit_code}; source was kept.",)

    return InstallInfo(
        source_path=source_path,
        destination=destination,
        extracted_paths=(),
        kind=kind,
        notes=notes,
        keep_source=keep_source,
        source_removed=source_removed,
        process_id=process_id,
        exit_code=exit_code,
        success_verified=success_verified,
        verified_paths=verified_paths,
        installed_programs=installed_programs,
    )


def install_appimage(
    path: str | Path,
    *,
    untrusted: bool = False,
    provider: str | None = None,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
    links: Sequence[tuple[str, str]] | None = None,
    no_links: bool = False,
) -> InstallInfo:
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
    _selected, link_paths, shortcut_paths = _create_launchers(
        context,
        (installed_path,),
        links=links,
        no_links=no_links,
    )
    return InstallInfo(
        source_path=source_path,
        destination=destination,
        extracted_paths=(installed_path,),
        kind=INSTALL_APPIMAGE,
        executable_paths=(installed_path,),
        link_paths=link_paths,
        shortcut_paths=shortcut_paths,
        notes=("AppImage marked executable.",),
        source_removed=source_removed,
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

    :raises ValueError: when ``source`` is not a package, the version is not installed,
        or ``origin`` is empty.
    """
    path = _install_path(source)
    _check_origin(origin)
    kind = syspkg.package_kind(path)
    if kind is None:
        raise ValueError(f"--confirm requires a .deb or .rpm package: {path.name}")
    if not path.is_file():
        raise FileNotFoundError(path)
    context = _install_context(path, untrusted=untrusted, provider=provider, owner=owner, repo=repo, tag=tag)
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
    data = load_metadata(_metadata_file())
    repo_key = make_repo_key(context.provider, context.owner, context.repo)
    replaced = [
        record
        for record in installed_records(data)
        if record.repo_key == repo_key
        and record.data.get("kind") == INSTALL_SYSTEM_PACKAGE
        and record.data.get("package_name") == package.name
    ]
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
    )
    _record_successful_install(context, info, SelectionInputs(ext=kind), origin)
    return info
