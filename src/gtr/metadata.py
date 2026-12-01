from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from .config import CONF


METADATA_VERSION = 1


@dataclass(frozen=True)
class InstallMetadata:
    id: str
    status: str
    owner: str
    repo: str
    tag: str
    installed_at: str
    source_path: Path
    destination: Path
    kind: str
    extracted_paths: tuple[Path, ...]
    executable_paths: tuple[Path, ...]
    link_paths: tuple[Path, ...]
    shortcut_paths: tuple[Path, ...]
    pipx_name: str | None = None
    keep_source: bool = False
    source_removed: bool = False
    notes: tuple[str, ...] = ()
    process_id: int | None = None
    exit_code: int | None = None
    success_verified: bool = False
    verified_paths: tuple[Path, ...] = ()
    installed_programs: tuple[str, ...] = ()
    selection: dict[str, Any] | None = None
    """Asset selection inputs for installs downloaded by ``install -D``; ``None`` otherwise."""
    package_name: str | None = None
    package_version: str | None = None
    package_manager: str | None = None
    """System package fields, set only for confirmed ``system_package`` records."""


@dataclass(frozen=True)
class InstallRecord:
    repo_key: str
    owner: str
    repo: str
    data: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.data["id"])

    @property
    def tag(self) -> str:
        return str(self.data["tag"])

    @property
    def destination(self) -> Path:
        return Path(str(self.data["destination"])).expanduser()


def metadata_path() -> Path:
    app_dir = Path(str(CONF.get("APP_DIR") or "~/Apps")).expanduser()
    return app_dir / ".gtr"


def load_metadata(path: Path | None = None) -> dict[str, Any]:
    registry_path = path or metadata_path()
    if not registry_path.exists():
        return {"version": METADATA_VERSION, "repos": {}}
    data = yaml.safe_load(registry_path.read_text())
    if data is None:
        return {"version": METADATA_VERSION, "repos": {}}
    if not isinstance(data, dict):
        raise ValueError(f"Invalid gtr metadata file: {registry_path}")
    repos = data.get("repos")
    if repos is None:
        data["repos"] = {}
    elif not isinstance(repos, dict):
        raise ValueError(f"Invalid gtr metadata repos: {registry_path}")
    data["version"] = data.get("version", METADATA_VERSION)
    return data


def save_metadata(data: dict[str, Any], path: Path | None = None) -> None:
    registry_path = path or metadata_path()
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    if registry_path.exists() and registry_path.is_dir():
        raise IsADirectoryError(registry_path)
    registry_path.write_text(yaml.safe_dump(data, sort_keys=False))


def record_install(metadata: InstallMetadata, path: Path | None = None) -> None:
    data = load_metadata(path)
    repos = data.setdefault("repos", {})
    if not isinstance(repos, dict):
        raise ValueError("Invalid gtr metadata repos")

    repo_key = f"{metadata.owner}/{metadata.repo}"
    repo_data = repos.setdefault(
        repo_key,
        {"owner": metadata.owner, "repo": metadata.repo, "installs": []},
    )
    if not isinstance(repo_data, dict):
        raise ValueError(f"Invalid gtr metadata repo entry: {repo_key}")
    installs = repo_data.setdefault("installs", [])
    if not isinstance(installs, list):
        raise ValueError(f"Invalid gtr metadata installs for: {repo_key}")

    installs.append(_install_metadata_model(metadata))
    save_metadata(data, path)


def installed_records(data: dict[str, Any]) -> list[InstallRecord]:
    repos = data.get("repos", {})
    if not isinstance(repos, dict):
        raise ValueError("Invalid gtr metadata repos")
    records: list[InstallRecord] = []
    for repo_key, repo_data in repos.items():
        if not isinstance(repo_key, str) or not isinstance(repo_data, dict):
            raise ValueError(f"Invalid gtr metadata repo entry: {repo_key}")
        owner = str(repo_data.get("owner") or repo_key.split("/", maxsplit=1)[0])
        repo = str(repo_data.get("repo") or repo_key.split("/", maxsplit=1)[-1])
        installs = repo_data.get("installs", [])
        if not isinstance(installs, list):
            raise ValueError(f"Invalid gtr metadata installs for: {repo_key}")
        for install_record in installs:
            if not isinstance(install_record, dict):
                raise ValueError(f"Invalid gtr metadata install record for: {repo_key}")
            if install_record.get("status") == "installed":
                records.append(
                    InstallRecord(
                        repo_key=repo_key,
                        owner=owner,
                        repo=repo,
                        data=install_record,
                    )
                )
    return records


def resolve_repo_key(data: dict[str, Any], name: str) -> str:
    repos = data.get("repos", {})
    if not isinstance(repos, dict):
        raise ValueError("Invalid gtr metadata repos")
    if "/" in name:
        if name not in repos:
            raise ValueError(f"No installed repo matches: {name}")
        return name

    matches = [
        repo_key
        for repo_key, repo_data in repos.items()
        if isinstance(repo_key, str)
        and isinstance(repo_data, dict)
        and str(repo_data.get("repo") or repo_key.split("/", maxsplit=1)[-1]) == name
    ]
    if not matches:
        raise ValueError(f"No installed repo matches: {name}")
    if len(matches) > 1:
        choices = ", ".join(sorted(matches))
        raise ValueError(f"Repo name is ambiguous: {name}. Matches: {choices}")
    return matches[0]


def delete_install_record(data: dict[str, Any], repo_key: str, install_id: str) -> None:
    repos = data.get("repos", {})
    if not isinstance(repos, dict):
        raise ValueError("Invalid gtr metadata repos")
    repo_data = repos.get(repo_key)
    if not isinstance(repo_data, dict):
        raise ValueError(f"No installed repo matches: {repo_key}")
    installs = repo_data.get("installs", [])
    if not isinstance(installs, list):
        raise ValueError(f"Invalid gtr metadata installs for: {repo_key}")
    repo_data["installs"] = [
        install_record
        for install_record in installs
        if not isinstance(install_record, dict) or str(install_record.get("id")) != install_id
    ]
    if not repo_data["installs"]:
        del repos[repo_key]


def new_install_id(tag: str, filename: str) -> tuple[str, str]:
    installed_at = datetime.now(UTC).isoformat()
    return f"{tag}:{filename}:{installed_at}", installed_at


def _paths(paths: tuple[Path, ...]) -> list[str]:
    return [str(path) for path in paths]


def _install_metadata_model(metadata: InstallMetadata) -> dict[str, Any]:
    return {
        "id": metadata.id,
        "status": metadata.status,
        "owner": metadata.owner,
        "repo": metadata.repo,
        "tag": metadata.tag,
        "installed_at": metadata.installed_at,
        "source_path": str(metadata.source_path),
        "destination": str(metadata.destination),
        "kind": metadata.kind,
        "extracted_paths": _paths(metadata.extracted_paths),
        "executable_paths": _paths(metadata.executable_paths),
        "link_paths": _paths(metadata.link_paths),
        "shortcut_paths": _paths(metadata.shortcut_paths),
        "pipx_name": metadata.pipx_name,
        "keep_source": metadata.keep_source,
        "source_removed": metadata.source_removed,
        "notes": list(metadata.notes),
        "process_id": metadata.process_id,
        "exit_code": metadata.exit_code,
        "success_verified": metadata.success_verified,
        "verified_paths": _paths(metadata.verified_paths),
        "installed_programs": list(metadata.installed_programs),
        "selection": metadata.selection,
        "package_name": metadata.package_name,
        "package_version": metadata.package_version,
        "package_manager": metadata.package_manager,
    }
