from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import requests

from .config import get_config
from .sessions import get_provider_session

GITHUB = "github"
GITLAB = "gitlab"
GITEA = "gitea"

PROVIDERS: list[str] = [GITHUB, GITLAB, GITEA]
RELEASE_DRAFT = "draft"
RELEASE_PRERELEASE = "prerelease"
RELEASE_STABLE = "stable"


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
            for custom_repo in get_config().custom_repos:
                if custom_repo.url.startswith(base_url):
                    provider = custom_repo.provider
                    break

        if provider == GITHUB:
            return Github(base_url=base_url, owner=owner, repo=repo)
        if provider in {GITLAB, GITEA}:
            return Remote(base_url=base_url, provider=provider, owner=owner, repo=repo)
        return None

    @staticmethod
    def parse_commit_url(url: str) -> CommitTarget:
        split = urlsplit(url)
        path_parts = split.path.strip("/").split("/")
        if not split.scheme or not split.netloc or len(path_parts) < 4:
            raise ValueError(f"Invalid commit URL: {url}")
        if path_parts[2] != "commit" or not path_parts[3]:
            raise ValueError(f"Invalid commit URL: {url}")

        remote = Remote.parse_url(url)
        if remote is None:
            raise ValueError(f"Unknown provider for URL: {url}")
        if not isinstance(remote, Github):
            raise ValueError(f"Commit tracking is not implemented for provider: {remote.provider}")
        return CommitTarget(remote=remote, commit_id=path_parts[3])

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

    def download_asset(self, tag: str | None, ext: str) -> str | None:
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
        token = get_config().token_for(GITHUB)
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

    def download_asset(self, tag: str | None, ext: str) -> str | None:
        owner, repo = self._repo_path()
        version = tag or self.get_latest_release().tag_name
        # TODO: download asset and save it into CONF.APP_DIR.
        return f"https://github.com/{owner}/{repo}/archive/refs/tags/v{version}{ext}"
