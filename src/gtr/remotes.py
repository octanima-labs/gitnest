from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import requests

from .sessions import get_provider_session
from .utils import CONF

GITHUB = "github"
GITLAB = "gitlab"
GITEA = "gitea"

PROVIDERS: list[str] = [GITHUB, GITLAB, GITEA]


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


def _conf_value(*keys: str) -> Any | None:
    value: Any = CONF
    for key in keys:
        if isinstance(value, Mapping):
            value = value.get(key)
        else:
            value = getattr(value, key, None)
        if value is None:
            return None
    return value


def _custom_repos() -> Iterable[Any]:
    custom = _conf_value("custom_repos")
    if custom is None or isinstance(custom, str):
        return ()
    if isinstance(custom, Mapping):
        return custom.values()
    if isinstance(custom, Iterable):
        return custom
    return ()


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
            for custom_repo in _custom_repos():
                custom_url = getattr(custom_repo, "url", None)
                if isinstance(custom_repo, Mapping):
                    custom_url = custom_repo.get("url")
                if isinstance(custom_url, str) and custom_url.startswith(base_url):
                    custom_provider = getattr(custom_repo, "provider", None)
                    if isinstance(custom_repo, Mapping):
                        custom_provider = custom_repo.get("provider")
                    provider = custom_provider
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

    def list_tags(self) -> list[str]:
        raise NotImplementedError

    def get_latest_tag(self) -> str | None:
        raise NotImplementedError

    def get_tag(self, tag: str | None) -> str | None:
        if tag is None:
            return self.get_latest_tag()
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
        token = _conf_value("github", "token")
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

    def get_latest_tag(self) -> str | None:
        owner, repo = self._repo_path()
        try:
            data = self._get(
                f"https://api.github.com/repos/{owner}/{repo}/releases/latest",
            ).json()
        except requests.RequestException:
            return None

        tag = data.get("tag_name") if isinstance(data, Mapping) else None
        if not isinstance(tag, str):
            return None
        return tag.lstrip("v")

    def download_asset(self, tag: str | None, ext: str) -> str | None:
        owner, repo = self._repo_path()
        version = tag or self.get_latest_tag()
        if version is None:
            return None
        # TODO: download asset and save it into CONF.APP_DIR.
        return f"https://github.com/{owner}/{repo}/archive/refs/tags/v{version}{ext}"
