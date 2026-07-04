from __future__ import annotations

import tarfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .config import CONF
from .remotes import DownloadInfo


@dataclass(frozen=True)
class InstallInfo:
    source_path: Path
    destination: Path
    extracted_paths: tuple[Path, ...]
    cleanup: bool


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
        return source.path
    return Path(source)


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


def install(source: DownloadInfo | str | Path, *, cleanup: bool = True) -> InstallInfo:
    path = _install_path(source)
    if _check_file_ext(path, [".tar", ".tgz", ".tar.gz"]):
        return install_tar(path, cleanup=cleanup)
    if _check_file_ext(path, ".zip"):
        return install_zip(path, cleanup=cleanup)
    raise ValueError(f"Unsupported install archive: {path.name}")


def install_tar(source: DownloadInfo | str | Path, *, cleanup: bool = True) -> InstallInfo:
    path = _install_path(source)
    destination = Path(str(CONF.get("APP_DIR") or "~/Apps")).expanduser()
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

    if cleanup:
        path.unlink()
    return InstallInfo(
        source_path=path,
        destination=destination,
        extracted_paths=tuple(extracted),
        cleanup=cleanup,
    )


def install_zip(source: DownloadInfo | str | Path, *, cleanup: bool = True) -> InstallInfo:
    path = _install_path(source)
    destination = Path(str(CONF.get("APP_DIR") or "~/Apps")).expanduser()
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

    if cleanup:
        path.unlink()
    return InstallInfo(
        source_path=path,
        destination=destination,
        extracted_paths=tuple(extracted),
        cleanup=cleanup,
    )


def install_windows(path: str | Path) -> None:
    # .exe and .msi support is intentionally deferred.
    raise NotImplementedError


def install_appimage(path: str | Path) -> None:
    raise NotImplementedError
