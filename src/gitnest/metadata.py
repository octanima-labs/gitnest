"""Install records in ``APP_DIR/installs.yaml``.

The file (format :data:`METADATA_VERSION`) groups records by ``provider/owner/repo`` key
and keeps every installed version of an app as its own record, with everything needed
to switch, update, or uninstall it later: paths, kind, launchers, pipx and package
details, selection inputs, origin, and the SHA-256 verification outcome.
:mod:`gitnest.utils` writes it; nothing else should. Files with another format version are refused, never migrated.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from .config import CONF, app_dir


METADATA_VERSION = 2
"""Version 2 keys repositories by ``provider/owner/repo``."""
METADATA_FILENAME = "installs.yaml"
"""Install records live at ``APP_DIR/installs.yaml``."""


def make_repo_key(provider: str, owner: str, repo: str) -> str:
    """Return the ``provider/owner/repo`` key that groups install records.

    A nested owner (``group/subgroup``) adds segments, so a key cannot be split back reliably:
    the ``owner`` and ``repo`` fields stored with each repository entry are authoritative.
    """
    return f"{provider}/{owner}/{repo}"


@dataclass(frozen=True)
class InstallMetadata:
    """A new install record, as :func:`record_install` writes it.

    ``id`` comes from :func:`new_install_id`; ``status`` is ``installed``. Paths are absolute.
    """

    id: str
    status: str
    provider: str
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
    """pipx app (venv) name used by ``pipx uninstall``: the package name plus ``pipx_suffix``."""
    pipx_suffix: str | None = None
    """``pipx install --suffix`` value, reused by updates. Records without the key load with ``None``."""
    keep_source: bool = False
    source_removed: bool = False
    notes: tuple[str, ...] = ()
    process_id: int | None = None
    exit_code: int | None = None
    success_verified: bool = False
    verified: bool | None = None
    """For ``windows_installer`` records: ``True`` when ``--program`` matched an installed program,
    ``False`` when recorded on acknowledgment alone. Other kinds and older records load with ``None``."""
    programs: list[dict[str, Any]] | None = None
    """For verified ``windows_installer`` records: the matched programs as ``{name, version}``
    mappings; ``None`` otherwise and in older records."""
    selection: dict[str, Any] | None = None
    """Asset selection inputs for installs downloaded by ``install -D``; ``None`` otherwise."""
    package_name: str | None = None
    package_version: str | None = None
    package_manager: str | None = None
    """System package fields, set only for confirmed ``system_package`` records."""
    venv: Path | None = None
    """Virtual environment root of a ``python_wheel`` install; records without the key load with ``None``."""
    origin: str | None = None
    """Where the installed file came from: a URL or free text, for display only.

    Set from ``--origin`` for local-path installs and to the downloaded file URL by
    ``install -D``. Records without the key load with ``None``.
    """
    icon_path: Path | None = None
    """Absolute path of the image the version's Linux user-menu shortcuts show; ``None`` for no icon."""
    icon_source: str | None = None
    """Where ``icon_path`` came from: ``appimage``, ``archive``, or ``option``; ``None`` for no icon."""
    startup_wm_class: str | None = None
    """``StartupWMClass`` from the app's desktop entry, written into its Linux shortcuts."""
    categories: str | None = None
    """``Categories`` from the app's desktop entry; ``None`` writes the default ``Utility;``.

    Records without the four shortcut keys load with ``None``: their shortcuts get no icon.
    """
    sha256: str | None = None
    """SHA-256 digest of the installed file; ``None`` for directory installs (``.app``) and older records."""
    digest_source: str | None = None
    """Source of the expected digest the file matched: ``user``, ``forge``, or ``checksum-file``;
    ``None`` when it was unverified (see :class:`gitnest.digests.Verification`)."""
    checksum_file: str | None = None
    """Name of the checksum file that supplied the digest, for ``checksum-file``; else ``None``."""


@dataclass(frozen=True)
class InstallRecord:
    """A stored install record with its repository; ``data`` is the record mapping as loaded."""

    repo_key: str
    provider: str
    owner: str
    repo: str
    data: dict[str, Any]

    @property
    def id(self) -> str:
        """Install ID, ``TAG:FILENAME:INSTALLED_AT``."""
        return str(self.data["id"])

    @property
    def tag(self) -> str:
        """Installed release tag."""
        return str(self.data["tag"])

    @property
    def destination(self) -> Path:
        """The ``APP_DIR/PROVIDER/OWNER/REPO/TAG`` directory the record installed into."""
        return Path(str(self.data["destination"])).expanduser()


def metadata_path() -> Path:
    """Return ``APP_DIR/installs.yaml``, where install records are kept."""
    return app_dir(CONF) / METADATA_FILENAME


def load_metadata(path: Path | None = None) -> dict[str, Any]:
    """Load the install metadata file, or an empty registry when it is missing.

    :raises ValueError: for malformed files and files with a format version this gitnest does not read.
    """
    registry_path = path or metadata_path()
    if not registry_path.exists():
        return {"version": METADATA_VERSION, "repos": {}}
    data = yaml.safe_load(registry_path.read_text())
    if data is None:
        return {"version": METADATA_VERSION, "repos": {}}
    if not isinstance(data, dict):
        raise ValueError(f"Invalid gitnest metadata file: {registry_path}")
    repos = data.get("repos")
    if repos is None:
        data["repos"] = {}
    elif not isinstance(repos, dict):
        raise ValueError(f"Invalid gitnest metadata repos: {registry_path}")
    version = data.get("version", METADATA_VERSION)
    if version != METADATA_VERSION:
        raise ValueError(
            f"gitnest metadata file {registry_path} uses format version {version}, which this gitnest version does not "
            "read. Uninstall those apps with the gitnest version that wrote it (or remove the file and the app "
            "directories it lists), then reinstall them."
        )
    data["version"] = version
    return data


def save_metadata(data: dict[str, Any], path: Path | None = None) -> None:
    """Write ``data`` (as loaded by :func:`load_metadata`) to ``path``, default ``APP_DIR/installs.yaml``."""
    registry_path = path or metadata_path()
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    if registry_path.exists() and registry_path.is_dir():
        raise IsADirectoryError(registry_path)
    registry_path.write_text(yaml.safe_dump(data, sort_keys=False))


def record_install(metadata: InstallMetadata, path: Path | None = None) -> None:
    """Append ``metadata`` to its repository's records and save the file."""
    data = load_metadata(path)
    repos = data.setdefault("repos", {})
    if not isinstance(repos, dict):
        raise ValueError("Invalid gitnest metadata repos")

    repo_key = make_repo_key(metadata.provider, metadata.owner, metadata.repo)
    repo_data = repos.setdefault(
        repo_key,
        {"provider": metadata.provider, "owner": metadata.owner, "repo": metadata.repo, "installs": []},
    )
    if not isinstance(repo_data, dict):
        raise ValueError(f"Invalid gitnest metadata repo entry: {repo_key}")
    installs = repo_data.setdefault("installs", [])
    if not isinstance(installs, list):
        raise ValueError(f"Invalid gitnest metadata installs for: {repo_key}")

    installs.append(_install_metadata_model(metadata))
    save_metadata(data, path)


def installed_records(data: dict[str, Any]) -> list[InstallRecord]:
    """Return every record with status ``installed``, in file order.

    :raises ValueError: for malformed repository entries or keys.
    """
    repos = data.get("repos", {})
    if not isinstance(repos, dict):
        raise ValueError("Invalid gitnest metadata repos")
    records: list[InstallRecord] = []
    for repo_key, repo_data in repos.items():
        if not isinstance(repo_key, str) or not isinstance(repo_data, dict):
            raise ValueError(f"Invalid gitnest metadata repo entry: {repo_key}")
        key_parts = repo_key.split("/", maxsplit=2)
        if len(key_parts) != 3:
            raise ValueError(f"Invalid gitnest metadata repo key (expected provider/owner/repo): {repo_key}")
        provider = str(repo_data.get("provider") or key_parts[0])
        owner = str(repo_data.get("owner") or key_parts[1])
        repo = str(repo_data.get("repo") or key_parts[2])
        installs = repo_data.get("installs", [])
        if not isinstance(installs, list):
            raise ValueError(f"Invalid gitnest metadata installs for: {repo_key}")
        for install_record in installs:
            if not isinstance(install_record, dict):
                raise ValueError(f"Invalid gitnest metadata install record for: {repo_key}")
            if install_record.get("status") == "installed":
                records.append(
                    InstallRecord(
                        repo_key=repo_key,
                        provider=provider,
                        owner=owner,
                        repo=repo,
                        data=install_record,
                    )
                )
    return records


def resolve_repo_key(data: dict[str, Any], name: str) -> str:
    """Return the ``provider/owner/repo`` key that ``name`` identifies.

    ``name`` is a full ``provider/owner/repo`` key or any trailing part of one made of
    whole ``/``-separated segments (``owner/repo``, ``subgroup/repo``, or the repository
    name, also for nested owners such as ``group/subgroup``); short forms must identify a
    single repository.

    :raises ValueError: when nothing matches or several repositories match.
    """
    repos = data.get("repos", {})
    if not isinstance(repos, dict):
        raise ValueError("Invalid gitnest metadata repos")
    if name in repos:
        return name
    keys = [repo_key for repo_key, repo_data in repos.items() if isinstance(repo_key, str) and isinstance(repo_data, dict)]
    return match_repo_key(keys, name)


def match_repo_key(keys: Iterable[str], name: str, *, kind: str = "installed repo") -> str:
    """Return the key among ``keys`` that ``name`` identifies, with the :func:`resolve_repo_key` rules.

    ``name`` is a full ``provider/owner/repo`` key or any trailing part of one made of whole
    ``/``-separated segments. ``kind`` names the searched repositories in error messages.

    :raises ValueError: when nothing matches or several repositories match.
    """
    candidates = list(dict.fromkeys(keys))
    if name in candidates:
        return name
    wanted = name.split("/")
    matches = [repo_key for repo_key in candidates if repo_key.split("/")[-len(wanted) :] == wanted]
    if not matches:
        raise ValueError(f"No {kind} matches: {name}")
    if len(matches) > 1:
        choices = ", ".join(sorted(matches))
        raise ValueError(f"Repo name is ambiguous: {name}. Matches: {choices}")
    return matches[0]


def delete_install_record(data: dict[str, Any], repo_key: str, install_id: str) -> None:
    """Remove record ``install_id`` of ``repo_key`` from ``data`` in place; drops the repository when empty.

    The caller saves ``data`` with :func:`save_metadata`.
    """
    repos = data.get("repos", {})
    if not isinstance(repos, dict):
        raise ValueError("Invalid gitnest metadata repos")
    repo_data = repos.get(repo_key)
    if not isinstance(repo_data, dict):
        raise ValueError(f"No installed repo matches: {repo_key}")
    installs = repo_data.get("installs", [])
    if not isinstance(installs, list):
        raise ValueError(f"Invalid gitnest metadata installs for: {repo_key}")
    repo_data["installs"] = [
        install_record
        for install_record in installs
        if not isinstance(install_record, dict) or str(install_record.get("id")) != install_id
    ]
    if not repo_data["installs"]:
        del repos[repo_key]


def new_install_id(tag: str, filename: str) -> tuple[str, str]:
    """Return a new install ID ``TAG:FILENAME:INSTALLED_AT`` and its UTC ISO 8601 timestamp."""
    installed_at = datetime.now(UTC).isoformat()
    return f"{tag}:{filename}:{installed_at}", installed_at


def _paths(paths: tuple[Path, ...]) -> list[str]:
    return [str(path) for path in paths]


def _install_metadata_model(metadata: InstallMetadata) -> dict[str, Any]:
    return {
        "id": metadata.id,
        "status": metadata.status,
        "provider": metadata.provider,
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
        "pipx_suffix": metadata.pipx_suffix,
        "keep_source": metadata.keep_source,
        "source_removed": metadata.source_removed,
        "notes": list(metadata.notes),
        "process_id": metadata.process_id,
        "exit_code": metadata.exit_code,
        "success_verified": metadata.success_verified,
        "verified": metadata.verified,
        "programs": metadata.programs,
        "selection": metadata.selection,
        "package_name": metadata.package_name,
        "package_version": metadata.package_version,
        "package_manager": metadata.package_manager,
        "venv": str(metadata.venv) if metadata.venv is not None else None,
        "origin": metadata.origin,
        "icon_path": str(metadata.icon_path) if metadata.icon_path is not None else None,
        "icon_source": metadata.icon_source,
        "startup_wm_class": metadata.startup_wm_class,
        "categories": metadata.categories,
        "sha256": metadata.sha256,
        "digest_source": metadata.digest_source,
        "checksum_file": metadata.checksum_file,
    }
