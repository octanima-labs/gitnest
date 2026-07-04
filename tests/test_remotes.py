import pytest
import requests
import responses

from gtr import CommitInfo, Github, Remote
from gtr import remotes
from gtr.config import CustomRepoConfig, GtrConfig, ProviderConfig
from gtr.sessions import clear_provider_sessions, get_provider_session


def setup_function() -> None:
    clear_provider_sessions()


def teardown_function() -> None:
    clear_provider_sessions()


def test_parse_github_url_returns_github_remote() -> None:
    remote = Remote.parse_url("https://github.com/apple/swift-protobuf/commit/abc123")

    assert isinstance(remote, Github)
    assert remote.provider == "github"
    assert remote.url == "https://github.com/apple/swift-protobuf"


def test_parse_custom_repo_url_uses_config(monkeypatch) -> None:
    monkeypatch.setattr(
        remotes,
        "get_config",
        lambda: GtrConfig(
            custom_repos=(
                CustomRepoConfig(
                    name="internal",
                    url="https://git.example.test",
                    provider="gitea",
                ),
            )
        ),
    )

    remote = Remote.parse_url("https://git.example.test/owner/repo/commit/abc123")

    assert remote is not None
    assert remote.provider == "gitea"
    assert remote.url == "https://git.example.test/owner/repo"


def test_parse_commit_url_returns_target() -> None:
    target = Remote.parse_commit_url(
        "https://github.com/apple/swift-protobuf/commit/abc123?diff=split#files"
    )

    assert isinstance(target.remote, Github)
    assert target.remote.url == "https://github.com/apple/swift-protobuf"
    assert target.commit_id == "abc123"


@pytest.mark.parametrize(
    "url",
    [
        "not-a-url",
        "https://github.com/apple/swift-protobuf",
        "https://github.com/apple/swift-protobuf/tree/abc123",
        "https://gitlab.com/apple/swift-protobuf/commit/abc123",
    ],
)
def test_parse_commit_url_raises_for_invalid_or_unsupported_urls(url: str) -> None:
    with pytest.raises(ValueError):
        Remote.parse_commit_url(url)


def test_github_instances_share_provider_session(monkeypatch) -> None:
    monkeypatch.setattr(
        remotes,
        "get_config",
        lambda: GtrConfig(github=ProviderConfig(token="secret")),
    )

    first = Github(owner="apple", repo="swift-protobuf")
    second = Github(owner="octanima-labs", repo="gtr")

    assert first._session() is second._session()
    assert first._session() is get_provider_session("github")
    assert first._session().headers["Authorization"] == "token secret"


def test_github_session_omits_auth_header_without_token(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "get_config", lambda: GtrConfig())

    session = Github(owner="apple", repo="swift-protobuf")._session()

    assert "Authorization" not in session.headers
    assert session.headers["Accept"] == "application/vnd.github+json"


@responses.activate
def test_track_commit_returns_typed_commit_info_list(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "get_config", lambda: GtrConfig())
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/commits/abc123",
        json={
            "sha": "abc123",
            "commit": {
                "message": "Add feature",
                "author": {"date": "2026-07-04T00:00:00Z"},
            },
        },
        status=200,
    )

    result = Github(owner="apple", repo="swift-protobuf").track_commit("abc123")

    assert result == [
        CommitInfo(
            sha="abc123",
            message="Add feature",
            date="2026-07-04T00:00:00Z",
        )
    ]
    assert "Authorization" not in responses.calls[0].request.headers


@responses.activate
def test_track_commit_returns_list_for_multiple_commits(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "get_config", lambda: GtrConfig())
    for sha in ("abc123", "def456"):
        responses.get(
            f"https://api.github.com/repos/apple/swift-protobuf/commits/{sha}",
            json={
                "sha": sha,
                "commit": {
                    "message": f"Commit {sha}",
                    "author": {"date": "2026-07-04T00:00:00Z"},
                },
            },
            status=200,
        )

    result = Github(owner="apple", repo="swift-protobuf").track_commit("abc123", "def456")

    assert result == [
        CommitInfo("abc123", "Commit abc123", "2026-07-04T00:00:00Z"),
        CommitInfo("def456", "Commit def456", "2026-07-04T00:00:00Z"),
    ]


@responses.activate
def test_track_commit_url_tracks_parsed_github_commit(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "get_config", lambda: GtrConfig())
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/commits/abc123",
        json={
            "sha": "abc123",
            "commit": {
                "message": "Track commit URL",
                "author": {"date": "2026-07-04T00:00:00Z"},
            },
        },
        status=200,
    )

    result = Remote.track_commit_url("https://github.com/apple/swift-protobuf/commit/abc123")

    assert result == [CommitInfo("abc123", "Track commit URL", "2026-07-04T00:00:00Z")]


@responses.activate
def test_track_commit_raises_for_http_errors(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "get_config", lambda: GtrConfig())
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/commits/missing",
        json={"message": "Not Found"},
        status=404,
    )

    with pytest.raises(requests.HTTPError):
        Github(owner="apple", repo="swift-protobuf").track_commit("missing")


def test_track_commit_raises_for_missing_commit_id() -> None:
    github = Github(owner="apple", repo="swift-protobuf")

    with pytest.raises(ValueError):
        github.track_commit()
    with pytest.raises(ValueError):
        github.track_commit("")
