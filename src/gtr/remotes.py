from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import requests

from .config import CONF
from .sessions import get_provider_session

GITHUB = "github"
GITLAB = "gitlab"
GITEA = "gitea"

PROVIDERS: list[str] = [GITHUB, GITLAB, GITEA]
RELEASE_DRAFT = "draft"
RELEASE_PRERELEASE = "prerelease"
RELEASE_STABLE = "stable"
DOWNLOAD_SOURCE_ASSET = "asset"
DOWNLOAD_SOURCE_ARCHIVE = "archive"
ARCHIVE_EXTENSIONS = {".zip", ".tar.gz", ".tgz"}
COMPOUND_EXTENSIONS = (".tar.gz",)
EXTENSION_CONTENT_TYPES = {
    ".tar": {"application/x-tar"},
    ".tar.gz": {"application/gzip", "application/x-gzip", "application/x-gtar"},
    ".tgz": {"application/gzip", "application/x-gzip", "application/x-gtar"},
    ".zip": {"application/zip", "application/x-zip-compressed"},
    ".whl": {"application/x-wheel+zip", "application/vnd.python-wheel"},
}
RESERVED_CONFIG_KEYS = {"APP_DIR", GITHUB, GITLAB, GITEA}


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
    remote: Remote
    kind: str
    commit_id: str | None = None
    tag: str | None = None
    filename: str | None = None
    ext: str | None = None
    latest: bool = False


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
    path: Path
    source_url: str
    filename: str
    tag_name: str
    source: str
    size: int
    release: ReleaseInfo
    asset: AssetInfo | None


def _conf_roots() -> set[str]:
    CONF.get("APP_DIR")
    return {entry.key.split(".", maxsplit=1)[0] for entry in getattr(CONF, "_entries", ())}


def _custom_provider_for_url(base_url: str) -> str | None:
    for root in _conf_roots() - RESERVED_CONFIG_KEYS:
        url = CONF.get(f"{root}.url")
        provider = CONF.get(f"{root}.provider")
        if isinstance(url, str) and isinstance(provider, str) and url.startswith(base_url):
            return provider
    return None


class Remote:
    def __init__(
        self,
        base_url: str | None = None,
        provider: str | None = None,
        owner: str | None = None,
        repo: str | None = None,
    ) -> None:
        self._base_url = base_url
        self._provider = provider
        self._owner = owner
        self._repo = repo

    @staticmethod
    def parse_url(url: str) -> Remote | None:
        split = urlsplit(url)
        path_parts = split.path.strip("/").split("/")
        if not split.scheme or not split.netloc or len(path_parts) < 2:
            return None

        base_url = f"{split.scheme}://{split.netloc}"
        owner, repo = path_parts[0:2]
        provider: str | None = None

        if "github" in split.netloc:
            provider = GITHUB
        elif "gitlab" in split.netloc:
            provider = GITLAB
        elif "gitea" in split.netloc:
            provider = GITEA
        else:
            provider = _custom_provider_for_url(base_url)

        if provider == GITHUB:
            return Github(base_url=base_url, owner=owner, repo=repo)
        if provider in {GITLAB, GITEA}:
            return Remote(base_url=base_url, provider=provider, owner=owner, repo=repo)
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
    def track_commit_url(url: str) -> list[CommitInfo]:
        target = Remote.parse_commit_url(url)
        return target.remote.track_commit(target.commit_id)

    @property
    def provider(self) -> str | None:
        return self._provider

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

    def download_asset(self, tag: str | None, ext: str) -> DownloadInfo:
        """
        :param tag: tag to be downloaded. If None, try to get last tag.
        :param ext: File extension to be downloaded. Usual '.tar.gz', '.exe', '.zip'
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
    def _normalize_ext(ext: str) -> str:
        if not ext:
            raise ValueError("Extension cannot be empty")
        return ext if ext.startswith(".") else f".{ext}"

    @staticmethod
    def _path_segment(value: str, name: str) -> str:
        if not value or value in {".", ".."} or "/" in value or "\\" in value:
            raise ValueError(f"Invalid {name} path segment: {value!r}")
        return value

    @classmethod
    def _tag_path_segment(cls, tag: str) -> str:
        return cls._path_segment(tag.replace("/", "-"), "tag")

    @staticmethod
    def _filename_from_url(url: str) -> str:
        filename = Path(unquote(urlsplit(url).path)).name
        if not filename:
            raise ValueError(f"Could not determine filename from URL: {url}")
        return filename

    @classmethod
    def _matching_assets(cls, release: ReleaseInfo, ext: str) -> list[AssetInfo]:
        content_types = EXTENSION_CONTENT_TYPES.get(ext, set())
        content_type_matches = [
            asset
            for asset in release.assets
            if asset.content_type is not None and asset.content_type.lower() in content_types
        ]
        if content_type_matches:
            return content_type_matches
        return [asset for asset in release.assets if asset.name.lower().endswith(ext.lower())]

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
    ) -> DownloadInfo:
        owner, repo = self._repo_path()
        app_dir = Path(str(CONF.get("APP_DIR") or "~/Apps")).expanduser()
        destination = (
            app_dir
            / self._path_segment(owner, "owner")
            / self._path_segment(repo, "repo")
            / self._tag_path_segment(release.tag_name)
        )
        path = destination / self._path_segment(filename, "filename")
        if path.exists():
            raise FileExistsError(path)

        response = self._get(source_url)
        destination.mkdir(parents=True, exist_ok=True)
        path.write_bytes(response.content)
        return DownloadInfo(
            path=path,
            source_url=source_url,
            filename=filename,
            tag_name=release.tag_name,
            source=source,
            size=path.stat().st_size,
            release=release,
            asset=asset,
        )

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

    def download_asset(self, tag: str | None, ext: str) -> DownloadInfo:
        owner, repo = self._repo_path()
        normalized_ext = self._normalize_ext(ext)
        release = self.get_release(tag) if tag is not None else self.get_latest_release()
        matching_assets = self._matching_assets(release, normalized_ext)
        if len(matching_assets) > 1:
            names = ", ".join(asset.name for asset in matching_assets)
            raise ValueError(f"Multiple release assets match {normalized_ext}: {names}")
        if matching_assets:
            asset = matching_assets[0]
            return self._download_to_app_dir(
                source_url=asset.download_url,
                filename=asset.name,
                release=release,
                asset=asset,
                source=DOWNLOAD_SOURCE_ASSET,
            )

        source_url = self._source_archive_url(owner, repo, release.tag_name, normalized_ext)
        return self._download_to_app_dir(
            source_url=source_url,
            filename=self._filename_from_url(source_url),
            release=release,
            asset=None,
            source=DOWNLOAD_SOURCE_ARCHIVE,
        )
