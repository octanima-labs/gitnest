from __future__ import annotations

import tarfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from shutil import move
import subprocess
import sys

from .config import CONF
from .remotes import DownloadInfo

INSTALL_ARCHIVE = "archive"
INSTALL_WINDOWS_EXECUTABLE = "windows_executable"
INSTALL_WINDOWS_INSTALLER = "windows_installer"
INSTALL_APPIMAGE = "appimage"
INSTALL_APP_BUNDLE = "app_bundle"
INSTALLER_NAME_MARKERS = ("setup", "installer", "install")


@dataclass(frozen=True)
class InstallInfo:
    source_path: Path
    destination: Path
    extracted_paths: tuple[Path, ...]
    kind: str
    executable_paths: tuple[Path, ...] = ()
    notes: tuple[str, ...] = ()
    keep_source: bool = False
    source_removed: bool = False
    process_id: int | None = None
    exit_code: int | None = None


@dataclass(frozen=True)
class _ArchiveMember:
    name: str
    path: PurePosixPath
    is_dir: bool


def _check_file_ext(path: str | Path, ext: str | list[str] | None) -> bool:
    if ext is None:
        return True
    if not isinstance(ext, list):
        ext = [ext]
    return any(Path(path).name.lower().endswith(item.lower()) for item in ext)


def _install_path(source: DownloadInfo | str | Path) -> Path:
    if isinstance(source, DownloadInfo):
        return source.path.expanduser()
    return Path(source).expanduser()


def _app_dir() -> Path:
    return Path(str(CONF.get("APP_DIR") or "~/Apps")).expanduser()


def _path_segment(value: str, name: str) -> str:
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError(f"Invalid {name} path segment: {value!r}")
    return value


def _tag_path_segment(tag: str) -> str:
    return _path_segment(tag.replace("/", "-"), "tag")


def _untrusted_destination(owner: str | None, repo: str | None, tag: str | None) -> Path:
    if owner is None or repo is None or tag is None:
        raise ValueError("owner, repo, and tag are required for untrusted installs")
    return _app_dir() / _path_segment(owner, "owner") / _path_segment(repo, "repo") / _tag_path_segment(tag)


def _install_destination(
    source_path: Path,
    *,
    untrusted: bool = False,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> Path:
    if untrusted:
        return _untrusted_destination(owner, repo, tag)
    if owner is not None or repo is not None or tag is not None:
        raise ValueError("owner, repo, and tag can only be used with untrusted installs")

    resolved_app_dir = _app_dir().resolve(strict=False)
    resolved_source = source_path.resolve(strict=False)
    if not resolved_source.is_relative_to(resolved_app_dir):
        raise ValueError(f"Cannot install outsourced tools: {source_path}")

    relative = resolved_source.relative_to(resolved_app_dir)
    if len(relative.parts) != 4:
        raise ValueError(
            "Install source must follow APP_DIR/{owner}/{repo}/{tag}/{filename}: "
            f"{source_path}"
        )
    return source_path.parent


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
    return True


def _run_installer(command: list[str]) -> tuple[int, int]:
    process = subprocess.Popen(command)
    return process.pid, process.wait()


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
            raise FileExistsError(target)
        seen.add(target)
        targets[name] = target
    return targets


def install(
    source: DownloadInfo | str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> InstallInfo:
    path = _install_path(source)
    _install_destination(path, untrusted=untrusted, owner=owner, repo=repo, tag=tag)
    if _check_file_ext(path, [".tar", ".tgz", ".tar.gz"]):
        return install_tar(
            path,
            keep_source=keep_source,
            untrusted=untrusted,
            owner=owner,
            repo=repo,
            tag=tag,
        )
    if _check_file_ext(path, ".zip"):
        return install_zip(
            path,
            keep_source=keep_source,
            untrusted=untrusted,
            owner=owner,
            repo=repo,
            tag=tag,
        )
    if _check_file_ext(path, [".exe", ".msi"]):
        return install_windows(
            path,
            keep_source=keep_source,
            untrusted=untrusted,
            owner=owner,
            repo=repo,
            tag=tag,
        )
    if _check_file_ext(path, [".appimage", ".AppImage"]):
        return install_appimage(path, untrusted=untrusted, owner=owner, repo=repo, tag=tag)
    if _check_file_ext(path, ".app") and path.is_dir():
        return install_app_bundle(path, untrusted=untrusted, owner=owner, repo=repo, tag=tag)
    raise ValueError(f"Unsupported install archive: {path.name}")


def install_tar(
    source: DownloadInfo | str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> InstallInfo:
    path = _install_path(source)
    destination = _install_destination(path, untrusted=untrusted, owner=owner, repo=repo, tag=tag)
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
        destination.mkdir(parents=True, exist_ok=True)
        extracted: list[Path] = []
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
                target.write_bytes(file_obj.read())
            extracted.append(target)

    source_removed = _delete_source(path, keep_source=keep_source)
    return InstallInfo(
        source_path=path,
        destination=destination,
        extracted_paths=tuple(extracted),
        kind=INSTALL_ARCHIVE,
        keep_source=keep_source,
        source_removed=source_removed,
    )


def install_zip(
    source: DownloadInfo | str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> InstallInfo:
    path = _install_path(source)
    destination = _install_destination(path, untrusted=untrusted, owner=owner, repo=repo, tag=tag)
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
        destination.mkdir(parents=True, exist_ok=True)
        extracted: list[Path] = []
        for member in zip_members:
            target = targets.get(member.filename)
            if target is None:
                continue
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=False)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(member))
            extracted.append(target)

    source_removed = _delete_source(path, keep_source=keep_source)
    return InstallInfo(
        source_path=path,
        destination=destination,
        extracted_paths=tuple(extracted),
        kind=INSTALL_ARCHIVE,
        keep_source=keep_source,
        source_removed=source_removed,
    )


def install_windows(
    path: str | Path,
    *,
    keep_source: bool = False,
    untrusted: bool = False,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> InstallInfo:
    source_path = Path(path).expanduser()
    destination = _install_destination(source_path, untrusted=untrusted, owner=owner, repo=repo, tag=tag)
    kind = _windows_kind(source_path)
    if kind == INSTALL_WINDOWS_EXECUTABLE:
        executable_path = source_path
        source_removed = False
        if not _is_relative_to(source_path, destination):
            destination.mkdir(parents=True, exist_ok=True)
            executable_path = destination / _path_segment(source_path.name, "filename")
            if executable_path.exists():
                raise FileExistsError(executable_path)
            move(str(source_path), str(executable_path))
            source_removed = True
        return InstallInfo(
            source_path=source_path,
            destination=destination,
            extracted_paths=(),
            kind=kind,
            executable_paths=(executable_path,),
            notes=("Windows executable classified only; no PATH changes were made.",),
            keep_source=keep_source,
            source_removed=source_removed,
        )

    if source_path.name.lower().endswith(".msi"):
        if sys.platform != "win32":
            raise RuntimeError("MSI installers can only be executed on Windows")
        command = ["msiexec", "/i", str(source_path)]
    else:
        command = [str(source_path)]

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

    source_removed = False
    notes: tuple[str, ...]
    if exit_code == 0:
        source_removed = _delete_source(source_path, keep_source=keep_source)
        notes = ("Installer exited with code 0; success is inferred from the process exit code.",)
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
    )


def install_appimage(
    path: str | Path,
    *,
    untrusted: bool = False,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> InstallInfo:
    source_path = Path(path).expanduser()
    destination = _install_destination(source_path, untrusted=untrusted, owner=owner, repo=repo, tag=tag)
    destination.mkdir(parents=True, exist_ok=True)
    if _is_relative_to(source_path, destination):
        installed_path = source_path
    else:
        installed_path = destination / _path_segment(source_path.name, "filename")
        if installed_path.exists():
            raise FileExistsError(installed_path)
        move(str(source_path), str(installed_path))

    installed_path.chmod(installed_path.stat().st_mode | 0o111)
    return InstallInfo(
        source_path=source_path,
        destination=destination,
        extracted_paths=(installed_path,),
        kind=INSTALL_APPIMAGE,
        executable_paths=(installed_path,),
        notes=("AppImage moved to APP_DIR and marked executable; no shortcut was created.",),
        source_removed=source_path != installed_path,
    )


def install_app_bundle(
    path: str | Path,
    *,
    untrusted: bool = False,
    owner: str | None = None,
    repo: str | None = None,
    tag: str | None = None,
) -> InstallInfo:
    source_path = Path(path).expanduser()
    destination = _install_destination(source_path, untrusted=untrusted, owner=owner, repo=repo, tag=tag)
    if not source_path.is_dir():
        raise ValueError(f"App bundle must be a directory: {source_path}")
    return InstallInfo(
        source_path=source_path,
        destination=destination,
        extracted_paths=(source_path,),
        kind=INSTALL_APP_BUNDLE,
        notes=("App bundle classified only; no copy or shortcut was created.",),
    )
