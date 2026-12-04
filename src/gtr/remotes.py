from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import requests

from . import ui
from .config import CONF
from .config import app_dir as config_app_dir
from .platforms import (
    COMPOUND_ASSET_EXTENSIONS,
    AssetPreferences,
    Platform,
    SelectionInputs,
    SelectionResult,
    host_package_kinds,
    is_host_platform,
    normalize_ext,
    normalize_pattern,
    pick_asset,
    resolve_platform,
    select_assets,
)
from .preferences import load_preferences
from .sessions import get_provider_session

log = logging.getLogger(__name__)

GITHUB = "github"
GITLAB = "gitlab"
GITEA = "gitea"
DIRECT = "direct"
"""Built-in provider for apps without a supported forge; it has no release operations."""

PROVIDERS: list[str] = [GITHUB, GITLAB, GITEA, DIRECT]
BUILTIN_PROVIDER_URLS = {
    GITHUB: "https://github.com",
    GITLAB: "https://gitlab.com",
    GITEA: "https://gitea.com",
}
TARGET_FORM = "PROVIDER/OWNER/REPO[/TAG][/SELECTOR]"
PATTERN_CHARS = frozenset("*?[")
RELEASE_DRAFT = "draft"
RELEASE_PRERELEASE = "prerelease"
RELEASE_STABLE = "stable"
DOWNLOAD_SOURCE_ASSET = "asset"
DOWNLOAD_SOURCE_ARCHIVE = "archive"
DOWNLOAD_CHUNK_SIZE = 1024 * 1024
PARTIAL_SUFFIX = ".part"
"""Suffix of a download in progress; the file is renamed to its final name once complete."""
ARCHIVE_EXTENSIONS = {".zip", ".tar.gz", ".tgz"}
COMPOUND_EXTENSIONS = COMPOUND_ASSET_EXTENSIONS
RESERVED_CONFIG_KEYS = {"APP_DIR", "BIN_DIR", "assets", GITHUB, GITLAB, GITEA, DIRECT}


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    message: str
    date: str

    def __str__(self) -> str:
        return f"({self.sha}) {self.message} ({self.date})"


@dataclass(frozen=True)
class CommitTarget:
    remote: Remote
    commit_id: str


@dataclass(frozen=True)
class RemoteURLTarget:
    """What a URL or release target names.

    ``kind`` is ``repo``, ``commit``, ``tag``, ``release``, ``asset``, or ``archive``.
    ``ext`` is the archive extension of archive URLs, the extension of asset URLs, or
    the extension selector of a release target; ``pattern`` is a release target's
    asset-name pattern selector.
    """

    remote: Remote
    kind: str
    commit_id: str | None = None
    tag: str | None = None
    filename: str | None = None
    ext: str | None = None
    latest: bool = False
    pattern: str | None = None


@dataclass(frozen=True)
class ProviderInfo:
    """A provider gtr knows: ``name`` names directories and records, ``type`` its API.

    ``base_url`` is ``None`` for :data:`DIRECT`, which no URL resolves to.
    """

    name: str
    type: str
    base_url: str | None


@dataclass(frozen=True)
class TagInfo:
    name: str
    sha: str
    url: str
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class AssetInfo:
    id: int
    name: str
    size: int
    download_url: str
    content_type: str | None
    created_at: str | None
    updated_at: str | None
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class ReleaseInfo:
    id: int
    tag_name: str
    name: str | None
    url: str
    created_at: str | None
    published_at: str | None
    classification: str
    assets: tuple[AssetInfo, ...]
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class DownloadInfo:
    """A release file stored under ``APP_DIR/provider/owner/repo/tag/filename``.

    ``reused`` is true when an existing file was kept instead of downloaded.
    ``selection`` records the inputs used to choose the asset, when any.
    """

    path: Path
    source_url: str
    filename: str
    tag_name: str
    source: str
    size: int
    release: ReleaseInfo
    asset: AssetInfo | None
    reused: bool = False
    selection: SelectionInputs | None = None


@dataclass(frozen=True)
class AssetResolution:
    """What a download would fetch, resolved without transferring the file.

    Exactly one of these describes the outcome: ``asset`` for an asset named by
    URL, ``source_url`` without ``asset`` for a source archive (requested or as a
    fallback), or ``selection`` for platform-based selection, whose candidates
    may be zero, one, or several.
    """

    release: ReleaseInfo
    inputs: SelectionInputs
    selection: SelectionResult[AssetInfo] | None = None
    asset: AssetInfo | None = None
    source_url: str | None = None

    @property
    def outcome(self) -> str:
        """Return ``exact``, ``source_archive``, ``selected``, ``ambiguous``, or ``no_match``."""
        if self.asset is not None:
            return "exact"
        if self.source_url is not None:
            return "source_archive"
        if self.selection is None or not self.selection.candidates:
            return "no_match"
        return "selected" if len(self.selection.candidates) == 1 else "ambiguous"

    def report(self) -> dict[str, Any]:
        """Return a YAML-safe dry-run report covering every release asset."""
        platform = self.selection.platform if self.selection is not None else None
        selected: str | None = None
        if self.asset is not None:
            selected = self.asset.name
        elif self.source_url is None and self.selection is not None and self.selection.selected is not None:
            selected = self.selection.selected.name

        assets: list[dict[str, Any]] = []
        if self.selection is not None:
            for decision in self.selection.decisions:
                if decision.name == selected:
                    status = "selected"
                elif decision.kept:
                    status = "candidate"
                else:
                    status = "excluded"
                assets.append({"name": decision.name, "status": status, "reason": decision.reason})
        else:
            for item in self.release.assets:
                if item.name == selected:
                    assets.append({"name": item.name, "status": "selected", "reason": None})
                else:
                    reason = "URL names another asset" if self.asset is not None else "source archive requested"
                    assets.append({"name": item.name, "status": "excluded", "reason": reason})

        candidates = (
            [item.name for item in self.selection.candidates]
            if self.selection is not None and self.source_url is None
            else ([selected] if selected else [])
        )
        return {
            "release": self.release.tag_name,
            "platform": None
            if platform is None
            else {"os": platform.os, "arch": platform.arch, "libc": platform.libc},
            "ext": self.inputs.ext,
            "pattern": self.inputs.pattern,
            "filters": list(self.inputs.filters),
            "result": self.outcome,
            "selected": selected,
            "candidates": candidates,
            "source_url": self.source_url,
            "preference": self.selection.preference if self.selection is not None else None,
            "variant": self.selection.variant if self.selection is not None else None,
            "ignored_preferences": list(self.selection.ignored_preferences) if self.selection is not None else [],
            "preference_notes": list(self.selection.preference_notes) if self.selection is not None else [],
            "assets": assets,
        }


def _conf_roots() -> set[str]:
    CONF.get("APP_DIR")
    return {entry.key.split(".", maxsplit=1)[0] for entry in getattr(CONF, "_entries", ())}


def _validate_provider_name(name: str) -> str:
    if not name or name.startswith(".") or "/" in name or "\\" in name:
        raise ValueError(
            f"Invalid custom provider name in configuration: {name!r}. Provider names become directory "
            "names under APP_DIR, so they cannot be empty, start with '.', or contain a path separator."
        )
    return name


def providers() -> dict[str, ProviderInfo]:
    """Return the known providers by name: the built-ins plus configured custom providers.

    The built-ins are ``github``, ``gitlab``, ``gitea``, and ``direct`` (apps without a
    supported forge, installed from manually downloaded files). A custom provider is a
    top-level configuration entry with ``url`` and ``provider`` keys; its entry name
    becomes the provider name. Entries named after a built-in never define a custom
    provider.

    :raises ValueError: when a custom provider name cannot be used as a directory name.
    """
    registry = {name: ProviderInfo(name=name, type=name, base_url=url) for name, url in BUILTIN_PROVIDER_URLS.items()}
    registry[DIRECT] = ProviderInfo(name=DIRECT, type=DIRECT, base_url=None)
    for root in sorted(_conf_roots() - RESERVED_CONFIG_KEYS):
        url = CONF.get(f"{root}.url")
        provider = CONF.get(f"{root}.provider")
        if isinstance(url, str) and isinstance(provider, str):
            name = _validate_provider_name(root)
            registry[name] = ProviderInfo(name=name, type=provider, base_url=url.rstrip("/"))
    return registry


def remote_for(provider: str, owner: str, repo: str) -> Remote:
    """Return the remote for ``owner/repo`` on the provider named ``provider``.

    Only the built-in ``github`` provider returns a :class:`Github` remote; other
    providers return a :class:`Remote` whose operations are not implemented yet.

    :raises ValueError: when ``provider`` is not a known provider name.
    """
    registry = providers()
    info = registry.get(provider)
    if info is None:
        raise ValueError(f"Unknown provider: {provider}. Known providers: {', '.join(sorted(registry))}")
    if info.name == GITHUB:
        return Github(owner=owner, repo=repo)
    return Remote(base_url=info.base_url, provider=info.type, owner=owner, repo=repo, name=info.name)


def require_release_support(remote: Remote, command: str) -> Github:
    """Return ``remote`` when gtr supports its release operations, else raise ``ValueError``.

    Call it before any network access. For :data:`DIRECT` the error explains how to
    install a manually downloaded file; for other providers it names the provider.

    :param command: what the user asked for, such as ``Download``, used in the message.
    """
    if isinstance(remote, Github):
        return remote
    if remote.name == DIRECT:
        context = "direct/OWNER/REPO/TAG"
        if remote._owner and remote._repo:
            context = f"direct/{remote._owner}/{remote._repo}/TAG"
        raise ValueError(
            f"{command} is not available for the direct provider: direct apps are downloaded manually. "
            f"Install the downloaded file with: gtr install --untrusted --from {context} PATH"
        )
    raise ValueError(f"{command} is not implemented for provider: {remote.name}")


def path_segment(value: str, name: str) -> str:
    """Return ``value`` when it is usable as one directory or file name, else raise ``ValueError``."""
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError(f"Invalid {name} path segment: {value!r}")
    return value


def tag_dir_name(tag: str) -> str:
    """Return the directory name of ``tag``: ``/`` becomes ``-``."""
    return path_segment(tag.replace("/", "-"), "tag")


def release_dir(app_dir: Path, provider: str, owner: str, repo: str, tag: str) -> Path:
    """Return ``app_dir/provider/owner/repo/tag-dir``, validating every segment."""
    return app_dir.joinpath(
        path_segment(provider, "provider"),
        path_segment(owner, "owner"),
        path_segment(repo, "repo"),
        tag_dir_name(tag),
    )


def _custom_provider_for_url(base_url: str) -> ProviderInfo | None:
    for info in providers().values():
        if info.name in BUILTIN_PROVIDER_URLS or info.base_url is None:
            continue
        if info.base_url.startswith(base_url):
            return info
    return None


class Remote:
    def __init__(
        self,
        base_url: str | None = None,
        provider: str | None = None,
        owner: str | None = None,
        repo: str | None = None,
        name: str | None = None,
    ) -> None:
        self._base_url = base_url
        self._provider = provider
        self._owner = owner
        self._repo = repo
        self._name = name or provider

    @staticmethod
    def is_url(value: str) -> bool:
        """Return whether ``value`` has a URL scheme and host (``C:\\path`` does not)."""
        split = urlsplit(value)
        return bool(split.scheme and split.netloc)

    @staticmethod
    def parse_url(url: str) -> Remote | None:
        split = urlsplit(url)
        path_parts = split.path.strip("/").split("/")
        if not split.scheme or not split.netloc or len(path_parts) < 2:
            return None

        base_url = f"{split.scheme}://{split.netloc}"
        owner, repo = path_parts[0:2]

        custom = _custom_provider_for_url(base_url)
        if custom is not None:
            return Remote(base_url=base_url, provider=custom.type, owner=owner, repo=repo, name=custom.name)
        if "github" in split.netloc:
            return Github(base_url=base_url, owner=owner, repo=repo)
        if "gitlab" in split.netloc:
            return Remote(base_url=base_url, provider=GITLAB, owner=owner, repo=repo)
        if "gitea" in split.netloc:
            return Remote(base_url=base_url, provider=GITEA, owner=owner, repo=repo)
        return None

    @staticmethod
    def parse_commit_url(url: str) -> CommitTarget:
        target = Remote.parse_url_target(url)
        if target.kind != "commit" or target.commit_id is None:
            raise ValueError(
                f"Invalid commit URL: {url}. Expected a URL ending in /commit/SHA, "
                "not a repository or release URL. "
                "Use gtr track --owner OWNER --repo REPO SHA if you have a commit ID."
            )
        if not isinstance(target.remote, Github):
            raise ValueError(f"Commit tracking is not implemented for provider: {target.remote.provider}")
        return CommitTarget(remote=target.remote, commit_id=target.commit_id)

    @staticmethod
    def _path_parts(url: str) -> list[str]:
        split = urlsplit(url)
        if not split.scheme or not split.netloc:
            return []
        return [unquote(part) for part in split.path.strip("/").split("/") if part]

    @staticmethod
    def _ext_from_filename(filename: str) -> str | None:
        lower = filename.lower()
        for ext in COMPOUND_EXTENSIONS:
            if lower.endswith(ext):
                return filename[-len(ext) :]
        suffix = Path(filename).suffix
        return suffix or None

    @staticmethod
    def _split_archive_tag(path_tail: list[str]) -> tuple[str, str] | None:
        filename = "/".join(path_tail)
        ext = Remote._ext_from_filename(filename)
        if ext is None:
            return None
        tag = filename[: -len(ext)]
        if not tag:
            return None
        return tag, ext

    @staticmethod
    def parse_url_target(url: str) -> RemoteURLTarget:
        remote = Remote.parse_url(url)
        if remote is None:
            raise ValueError(f"Unknown provider for URL: {url}")

        path_parts = Remote._path_parts(url)
        if len(path_parts) < 2:
            raise ValueError(f"Invalid repository URL: {url}")
        repo_tail = path_parts[2:]
        if not repo_tail:
            return RemoteURLTarget(remote=remote, kind="repo")

        if repo_tail[0] == "commit" and len(repo_tail) >= 2 and repo_tail[1]:
            return RemoteURLTarget(remote=remote, kind="commit", commit_id=repo_tail[1])

        if repo_tail[0] == "tree" and len(repo_tail) >= 2 and repo_tail[1]:
            return RemoteURLTarget(remote=remote, kind="tag", tag="/".join(repo_tail[1:]))

        if repo_tail[0:2] == ["releases", "latest"]:
            return RemoteURLTarget(remote=remote, kind="release", latest=True)

        if repo_tail[0:2] == ["releases", "tag"] and len(repo_tail) >= 3:
            return RemoteURLTarget(remote=remote, kind="release", tag="/".join(repo_tail[2:]))

        if repo_tail[0:2] == ["releases", "download"] and len(repo_tail) >= 4:
            tag = repo_tail[2]
            filename = repo_tail[-1]
            return RemoteURLTarget(
                remote=remote,
                kind="asset",
                tag=tag,
                filename=filename,
                ext=Remote._ext_from_filename(filename),
            )

        if repo_tail[0:3] == ["archive", "refs", "tags"] and len(repo_tail) >= 4:
            archive = Remote._split_archive_tag(repo_tail[3:])
            if archive is not None:
                tag, ext = archive
                return RemoteURLTarget(remote=remote, kind="archive", tag=tag, ext=ext)

        return RemoteURLTarget(remote=remote, kind="repo")

    @staticmethod
    def parse_target(text: str) -> RemoteURLTarget:
        """Parse a URL or a ``PROVIDER/OWNER/REPO[/TAG][/SELECTOR]`` release target.

        Arguments with a URL scheme and host go to :meth:`parse_url_target`. Other
        arguments are release targets: the first three segments name the provider,
        owner, and repository. A final segment that starts with ``.`` is an extension
        selector (like ``--ext``); one containing ``*``, ``?``, or ``[`` is an
        asset-name pattern (``*`` alone selects nothing). The segments in between form
        the tag, joined with ``/``; without them the target is the latest release.
        These rules are unambiguous because Git tag components cannot start with ``.``
        or contain those characters.

        :returns: a ``release`` target with ``tag``, ``latest``, ``ext``, and ``pattern``.
        :raises ValueError: for unknown providers and malformed targets.
        """
        if Remote.is_url(text):
            return Remote.parse_url_target(text)
        return Remote.parse_release_target(text)

    @staticmethod
    def parse_release_target(text: str) -> RemoteURLTarget:
        """Parse a ``PROVIDER/OWNER/REPO[/TAG][/SELECTOR]`` release target.

        See :meth:`parse_target` for the rules.
        """
        segments = text.split("/")
        registry = providers()
        if segments[0] not in registry:
            raise ValueError(
                f"Unknown provider in target {text!r}: {segments[0]}. Targets have the form {TARGET_FORM}. "
                f"Known providers: {', '.join(sorted(registry))}. Did you mean github/{text}?"
            )
        invalid = ValueError(f"Invalid release target {text!r}. Expected {TARGET_FORM}, e.g. github/OWNER/REPO/v1.0.0")
        if len(segments) < 3 or any(not segment or segment in {".", ".."} for segment in segments):
            raise invalid
        provider, owner, repo, *rest = segments
        selector: str | None = None
        if rest and (rest[-1].startswith(".") or PATTERN_CHARS & set(rest[-1])):
            selector = rest.pop()
        if any(part.startswith(".") or PATTERN_CHARS & set(part) for part in rest):
            raise invalid
        tag = "/".join(rest) or None
        ext: str | None = None
        pattern: str | None = None
        if selector is not None and PATTERN_CHARS & set(selector):
            pattern = None if selector == "*" else selector
        elif selector is not None:
            ext = selector
        return RemoteURLTarget(
            remote=remote_for(provider, owner, repo),
            kind="release",
            tag=tag,
            ext=ext,
            latest=tag is None,
            pattern=pattern,
        )

    @staticmethod
    def track_commit_url(url: str) -> list[CommitInfo]:
        target = Remote.parse_commit_url(url)
        return target.remote.track_commit(target.commit_id)

    @property
    def provider(self) -> str | None:
        """Provider type, such as ``github`` or ``gitea``."""
        return self._provider

    @property
    def name(self) -> str | None:
        """Provider name used for ``APP_DIR`` directories and install records.

        Equal to :attr:`provider` for built-in providers; the configuration entry
        name for custom providers.
        """
        return self._name

    @property
    def url(self) -> str:
        return f"{self._base_url}/{self._owner}/{self._repo}"

    def _repo_path(self) -> tuple[str, str]:
        if not self._owner or not self._repo:
            raise ValueError("Remote requires both owner and repo")
        return self._owner, self._repo

    def _session(self) -> requests.Session:
        if not self._provider:
            raise ValueError("Remote requires a provider")
        return get_provider_session(self._provider)

    def track_commit(self, *commit_ids: str) -> list[CommitInfo]:
        raise NotImplementedError

    def list_commits(self) -> list[CommitInfo]:
        raise NotImplementedError

    def list_tags(self) -> list[TagInfo]:
        raise NotImplementedError

    def get_latest_tag(self) -> TagInfo:
        raise NotImplementedError

    def get_tag(self, tag: str | None) -> TagInfo:
        if tag is None:
            return self.get_latest_tag()
        raise NotImplementedError

    def list_releases(self) -> list[ReleaseInfo]:
        raise NotImplementedError

    def get_latest_release(self) -> ReleaseInfo:
        raise NotImplementedError

    def get_release(self, tag: str) -> ReleaseInfo:
        raise NotImplementedError

    def resolve_asset(
        self,
        tag: str | None = None,
        ext: str | None = None,
        *,
        platform: Platform | None = None,
        filters: Sequence[str] = (),
        filename: str | None = None,
        source_archive: bool = False,
        release: ReleaseInfo | None = None,
        preferences: AssetPreferences | None = None,
        install_packages: bool = False,
        pattern: str | None = None,
    ) -> AssetResolution:
        """Resolve what :meth:`download_asset` would fetch, without downloading.

        See :meth:`download_asset` for the parameters.
        """
        raise NotImplementedError

    def download_asset(
        self,
        tag: str | None = None,
        ext: str | None = None,
        *,
        platform: Platform | None = None,
        filters: Sequence[str] = (),
        filename: str | None = None,
        source_archive: bool = False,
        choose: Callable[[Sequence[AssetInfo]], AssetInfo] | None = None,
        reuse: bool = False,
        release: ReleaseInfo | None = None,
        preferences: AssetPreferences | None = None,
        install_packages: bool = False,
        pattern: str | None = None,
    ) -> DownloadInfo:
        """Download a release asset or source archive into ``APP_DIR/provider/owner/repo/tag/filename``.

        :param tag: exact release tag; ``None`` uses the latest release.
        :param ext: asset kind such as ``.tar.gz``, ``.zip``, or ``.whl``; narrows selection.
        :param platform: target platform; ``None`` detects the host.
        :param filters: ``--asset-name`` substrings; a ``^`` prefix excludes.
        :param filename: exact asset name; skips platform selection.
        :param source_archive: download the repository source archive for ``ext``.
        :param choose: callback that picks one asset when several fit; ties raise without it.
        :param reuse: keep an existing destination file whose size matches the asset.
        :param release: already fetched release to use instead of looking it up.
        :param preferences: asset preferences for platform selection; ``None`` loads the
            configured ``assets.<os>`` preferences for the target OS. Ignored for exact
            filenames and source archives.
        :param install_packages: the download is for an install on this machine, so an
            explicit ``.deb``/``.rpm`` ``ext`` must be supported by this machine's Linux
            family. Preferred ``.deb``/``.rpm`` entries are always checked when the
            target is this machine.
        :param pattern: asset-name pattern (``*``, ``?``, ``[...]``; whole name, any case)
            applied before platform selection. A literal known extension at its end sets
            ``ext``. A pattern never falls back to the source archive and cannot be
            combined with ``filename`` or ``source_archive``.
        """
        raise NotImplementedError


class Github(Remote):
    def __init__(self, **kwargs: Any) -> None:
        kwargs["provider"] = GITHUB
        if kwargs.get("base_url") is None:
            kwargs["base_url"] = "https://github.com"
        super().__init__(**kwargs)
        self._configure_session()

    def _configure_session(self) -> requests.Session:
        session = self._session()
        token = CONF.get("github.token")
        if token:
            session.headers["Authorization"] = f"token {token}"
        else:
            session.headers.pop("Authorization", None)
        session.headers["Accept"] = "application/vnd.github+json"
        return session

    def _get(self, url: str, **kwargs: Any) -> requests.Response:
        timeout = kwargs.pop("timeout", 10)
        log.debug("GET %s", url)
        with ui.spinner(f"Querying {urlsplit(url).netloc}"):
            response = self._configure_session().get(url, timeout=timeout, **kwargs)
        response.raise_for_status()
        return response

    @staticmethod
    def _commit_info(commit: Mapping[str, Any]) -> CommitInfo:
        details = commit["commit"]
        author = details["author"]
        return CommitInfo(
            sha=str(commit["sha"]),
            message=str(details["message"]),
            date=str(author["date"]),
        )

    @staticmethod
    def _tag_info(tag: Mapping[str, Any]) -> TagInfo:
        commit = tag["commit"]
        return TagInfo(
            name=str(tag["name"]),
            sha=str(commit["sha"]),
            url=str(commit["url"]),
            raw=tag,
        )

    @staticmethod
    def _tag_info_from_ref(tag: str, ref: Mapping[str, Any]) -> TagInfo:
        ref_object = ref["object"]
        return TagInfo(
            name=tag,
            sha=str(ref_object["sha"]),
            url=str(ref_object["url"]),
            raw=ref,
        )

    @staticmethod
    def _asset_info(asset: Mapping[str, Any]) -> AssetInfo:
        return AssetInfo(
            id=int(asset["id"]),
            name=str(asset["name"]),
            size=int(asset["size"]),
            download_url=str(asset["browser_download_url"]),
            content_type=str(asset["content_type"]) if asset.get("content_type") is not None else None,
            created_at=str(asset["created_at"]) if asset.get("created_at") is not None else None,
            updated_at=str(asset["updated_at"]) if asset.get("updated_at") is not None else None,
            raw=asset,
        )

    @classmethod
    def _release_info(cls, release: Mapping[str, Any]) -> ReleaseInfo:
        if release.get("draft"):
            classification = RELEASE_DRAFT
        elif release.get("prerelease"):
            classification = RELEASE_PRERELEASE
        else:
            classification = RELEASE_STABLE

        return ReleaseInfo(
            id=int(release["id"]),
            tag_name=str(release["tag_name"]),
            name=str(release["name"]) if release.get("name") is not None else None,
            url=str(release.get("html_url") or release["url"]),
            created_at=str(release["created_at"]) if release.get("created_at") is not None else None,
            published_at=str(release["published_at"]) if release.get("published_at") is not None else None,
            classification=classification,
            assets=tuple(cls._asset_info(asset) for asset in release.get("assets", ())),
            raw=release,
        )

    @staticmethod
    def _filename_from_url(url: str) -> str:
        filename = Path(unquote(urlsplit(url).path)).name
        if not filename:
            raise ValueError(f"Could not determine filename from URL: {url}")
        return filename

    @staticmethod
    def _source_archive_url(owner: str, repo: str, tag: str, ext: str) -> str:
        archive_ext = ".tar.gz" if ext == ".tgz" else ext
        if archive_ext not in ARCHIVE_EXTENSIONS:
            raise ValueError(f"No release asset matches extension: {ext}")
        return f"https://github.com/{owner}/{repo}/archive/refs/tags/{quote(tag, safe='')}{archive_ext}"

    def _download_to_app_dir(
        self,
        *,
        source_url: str,
        filename: str,
        release: ReleaseInfo,
        asset: AssetInfo | None,
        source: str,
        reuse: bool = False,
        selection: SelectionInputs | None = None,
    ) -> DownloadInfo:
        owner, repo = self._repo_path()
        destination = release_dir(config_app_dir(CONF), self.name or GITHUB, owner, repo, release.tag_name)
        path = destination / path_segment(filename, "filename")
        reused = False
        if path.exists():
            if not reuse:
                raise FileExistsError(
                    f"Download destination already exists: {path}. Install it with gtr install {path}, "
                    "or remove it to download again."
                )
            size = path.stat().st_size
            if asset is not None and asset.size and size != asset.size:
                raise FileExistsError(
                    f"Existing download does not match the release asset size ({size} != {asset.size} bytes): "
                    f"{path}. Remove it and retry."
                )
            reused = True
        else:
            destination.mkdir(parents=True, exist_ok=True)
            self._stream_to(source_url, path, size=asset.size if asset is not None else None)
        if reused:
            log.log(ui.SUCCESS, "Reusing downloaded %s at %s", filename, path)
        else:
            log.log(ui.SUCCESS, "Downloaded %s to %s", filename, path)
        return DownloadInfo(
            path=path,
            source_url=source_url,
            filename=filename,
            tag_name=release.tag_name,
            source=source,
            size=path.stat().st_size,
            release=release,
            asset=asset,
            reused=reused,
            selection=selection,
        )

    def _stream_to(self, url: str, path: Path, *, size: int | None) -> None:
        """Download ``url`` to ``path`` with a progress bar; ``path`` appears only once complete.

        Chunks go to ``path.part``, which replaces ``path`` at the end and is removed on any
        failure or interruption.
        """
        partial = path.with_name(f"{path.name}{PARTIAL_SUFFIX}")
        log.debug("GET %s", url)
        try:
            with self._configure_session().get(url, timeout=10, stream=True) as response:
                response.raise_for_status()
                length = response.headers.get("Content-Length")
                total = int(length) if length and length.isdigit() else size or None
                with partial.open("wb") as file, ui.progress_bytes(path.name, total) as advance:
                    for chunk in response.iter_content(DOWNLOAD_CHUNK_SIZE):
                        file.write(chunk)
                        advance(len(chunk))
            os.replace(partial, path)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        log.debug("Wrote %s", path)

    def track_commit(self, *commit_ids: str) -> list[CommitInfo]:
        if not commit_ids:
            raise ValueError("At least one commit ID is required")

        owner, repo = self._repo_path()
        commits: list[CommitInfo] = []

        for commit_id in commit_ids:
            if not commit_id:
                raise ValueError("Commit ID cannot be empty")
            url = f"https://api.github.com/repos/{owner}/{repo}/commits/{commit_id}"
            commits.append(self._commit_info(self._get(url).json()))

        return commits

    def list_commits(self) -> list[CommitInfo]:
        owner, repo = self._repo_path()
        url = f"https://api.github.com/repos/{owner}/{repo}/commits"
        return [self._commit_info(commit) for commit in self._get(url).json()]

    def list_tags(self) -> list[TagInfo]:
        owner, repo = self._repo_path()
        url = f"https://api.github.com/repos/{owner}/{repo}/tags"
        return [self._tag_info(tag) for tag in self._get(url).json()]

    def get_latest_tag(self) -> TagInfo:
        tags = self.list_tags()
        if not tags:
            raise ValueError("Repository has no tags")
        return tags[0]

    def get_tag(self, tag: str | None) -> TagInfo:
        if tag is None:
            return self.get_latest_tag()
        if not tag:
            raise ValueError("Tag cannot be empty")
        owner, repo = self._repo_path()
        url = f"https://api.github.com/repos/{owner}/{repo}/git/ref/tags/{tag}"
        return self._tag_info_from_ref(tag, self._get(url).json())

    def list_releases(self) -> list[ReleaseInfo]:
        owner, repo = self._repo_path()
        url = f"https://api.github.com/repos/{owner}/{repo}/releases"
        return [self._release_info(release) for release in self._get(url).json()]

    def get_latest_release(self) -> ReleaseInfo:
        owner, repo = self._repo_path()
        url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        return self._release_info(self._get(url).json())

    def get_release(self, tag: str) -> ReleaseInfo:
        if not tag:
            raise ValueError("Tag cannot be empty")
        owner, repo = self._repo_path()
        url = f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}"
        return self._release_info(self._get(url).json())

    def _release_for(self, tag: str | None) -> ReleaseInfo:
        if tag is not None:
            return self.get_release(tag)
        try:
            return self.get_latest_release()
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code != 404:
                raise
            owner, repo = self._repo_path()
            raise ValueError(
                f"Repository {owner}/{repo} has no published releases (or does not exist). "
                f"Use a release tag URL such as https://github.com/{owner}/{repo}/releases/tag/TAG"
            ) from exc

    def resolve_asset(
        self,
        tag: str | None = None,
        ext: str | None = None,
        *,
        platform: Platform | None = None,
        filters: Sequence[str] = (),
        filename: str | None = None,
        source_archive: bool = False,
        release: ReleaseInfo | None = None,
        preferences: AssetPreferences | None = None,
        install_packages: bool = False,
        pattern: str | None = None,
    ) -> AssetResolution:
        owner, repo = self._repo_path()
        normalized_ext = normalize_ext(ext) if ext else None
        asset_pattern = normalize_pattern(pattern)
        if filename is not None and (normalized_ext or filters or platform or source_archive or asset_pattern):
            raise ValueError("An exact asset filename cannot be combined with ext, platform, pattern, or asset filters")
        if source_archive and asset_pattern is not None:
            raise ValueError("A source archive download cannot be combined with an asset-name pattern")
        resolved_release = release or self._release_for(tag)

        if filename is not None:
            for item in resolved_release.assets:
                if item.name == filename:
                    return AssetResolution(release=resolved_release, inputs=SelectionInputs(), asset=item)
            raise ValueError(f"Release {resolved_release.tag_name} has no asset named {filename}")

        if source_archive:
            if normalized_ext is None:
                raise ValueError("A source archive download requires an extension")
            return AssetResolution(
                release=resolved_release,
                inputs=SelectionInputs(ext=normalized_ext),
                source_url=self._source_archive_url(owner, repo, resolved_release.tag_name, normalized_ext),
            )

        target = platform or resolve_platform()
        is_host = is_host_platform(target)
        selection = select_assets(
            resolved_release.assets,
            target,
            ext=normalized_ext,
            filters=filters,
            check_interpreter=is_host,
            preferences=preferences if preferences is not None else load_preferences(target.os, CONF),
            package_kinds=host_package_kinds() if is_host or install_packages else None,
            check_explicit_packages=install_packages,
            pattern=asset_pattern,
        )
        inputs = SelectionInputs(
            os=target.os,
            arch=target.arch,
            libc=target.libc,
            ext=normalized_ext,
            filters=selection.filters,
            pattern=asset_pattern,
        )
        source_url: str | None = None
        archive_ext = ".tar.gz" if normalized_ext == ".tgz" else normalized_ext
        if (
            normalized_ext is not None
            and asset_pattern is None
            and not selection.kind_matched
            and archive_ext in ARCHIVE_EXTENSIONS
        ):
            source_url = self._source_archive_url(owner, repo, resolved_release.tag_name, normalized_ext)
        return AssetResolution(release=resolved_release, inputs=inputs, selection=selection, source_url=source_url)

    def download_asset(
        self,
        tag: str | None = None,
        ext: str | None = None,
        *,
        platform: Platform | None = None,
        filters: Sequence[str] = (),
        filename: str | None = None,
        source_archive: bool = False,
        choose: Callable[[Sequence[AssetInfo]], AssetInfo] | None = None,
        reuse: bool = False,
        release: ReleaseInfo | None = None,
        preferences: AssetPreferences | None = None,
        install_packages: bool = False,
        pattern: str | None = None,
    ) -> DownloadInfo:
        resolution = self.resolve_asset(
            tag,
            ext,
            platform=platform,
            filters=filters,
            filename=filename,
            source_archive=source_archive,
            release=release,
            preferences=preferences,
            install_packages=install_packages,
            pattern=pattern,
        )
        if resolution.asset is None and resolution.source_url is not None:
            return self._download_to_app_dir(
                source_url=resolution.source_url,
                filename=self._filename_from_url(resolution.source_url),
                release=resolution.release,
                asset=None,
                source=DOWNLOAD_SOURCE_ARCHIVE,
                reuse=reuse,
                selection=resolution.inputs,
            )

        if resolution.asset is not None:
            asset = resolution.asset
        elif resolution.selection is not None:
            asset = pick_asset(resolution.selection, choose=choose)
            inputs = resolution.inputs
            if inputs.os and inputs.arch:
                target = Platform(os=inputs.os, arch=inputs.arch, libc=inputs.libc)
                log.info("Selected %s for %s", asset.name, target)
        else:
            raise RuntimeError("Asset resolution produced no outcome")
        return self._download_to_app_dir(
            source_url=asset.download_url,
            filename=asset.name,
            release=resolution.release,
            asset=asset,
            source=DOWNLOAD_SOURCE_ASSET,
            reuse=reuse,
            selection=resolution.inputs,
        )
