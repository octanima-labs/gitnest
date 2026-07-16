import pytest
import requests
import responses

from gtr import AssetInfo, CommitInfo, DownloadInfo, Github, ReleaseInfo, Remote, RemoteURLTarget, TagInfo
from gtr import remotes
from gtr.sessions import clear_provider_sessions, get_provider_session


class _ConfEntry:
    def __init__(self, key: str) -> None:
        self.key = key


class _Conf:
    def __init__(self, **values: object) -> None:
        self._values = {
            "APP_DIR": "~/Apps",
            "github.token": None,
            "gitlab.token": None,
            "gitea.token": None,
        } | values
        self._entries = [_ConfEntry(key) for key in self._values]

    def get(self, key: str) -> object:
        return self._values.get(key)


def _conf(**values: object) -> _Conf:
    return _Conf(**values)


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
        "CONF",
        _conf(**{"internal.url": "https://git.example.test", "internal.provider": "gitea"}),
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
    ("url", "expected"),
    [
        (
            "https://github.com/apple/swift-protobuf/commit/abc123?diff=split#files",
            {"kind": "commit", "commit_id": "abc123", "tag": None, "filename": None, "ext": None, "latest": False},
        ),
        (
            "https://github.com/apple/swift-protobuf/releases/tag/v1.0.0",
            {"kind": "release", "commit_id": None, "tag": "v1.0.0", "filename": None, "ext": None, "latest": False},
        ),
        (
            "https://github.com/apple/swift-protobuf/releases/latest",
            {"kind": "release", "commit_id": None, "tag": None, "filename": None, "ext": None, "latest": True},
        ),
        (
            "https://github.com/apple/swift-protobuf/releases/download/v1.0.0/tool.tar.gz",
            {
                "kind": "asset",
                "commit_id": None,
                "tag": "v1.0.0",
                "filename": "tool.tar.gz",
                "ext": ".tar.gz",
                "latest": False,
            },
        ),
        (
            "https://github.com/apple/swift-protobuf/archive/refs/tags/v1.0.0.zip",
            {"kind": "archive", "commit_id": None, "tag": "v1.0.0", "filename": None, "ext": ".zip", "latest": False},
        ),
        (
            "https://github.com/apple/swift-protobuf/tree/v1.0.0",
            {"kind": "tag", "commit_id": None, "tag": "v1.0.0", "filename": None, "ext": None, "latest": False},
        ),
    ],
)
def test_parse_url_target_returns_github_context(url: str, expected: dict[str, object]) -> None:
    target = Remote.parse_url_target(url)

    assert isinstance(target, RemoteURLTarget)
    assert isinstance(target.remote, Github)
    assert target.remote.url == "https://github.com/apple/swift-protobuf"
    assert target.kind == expected["kind"]
    assert target.commit_id == expected["commit_id"]
    assert target.tag == expected["tag"]
    assert target.filename == expected["filename"]
    assert target.ext == expected["ext"]
    assert target.latest == expected["latest"]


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
        "CONF",
        _conf(**{"github.token": "secret"}),
    )

    first = Github(owner="apple", repo="swift-protobuf")
    second = Github(owner="octanima-labs", repo="gtr")

    assert first._session() is second._session()
    assert first._session() is get_provider_session("github")
    assert first._session().headers["Authorization"] == "token secret"


def test_github_session_omits_auth_header_without_token(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    session = Github(owner="apple", repo="swift-protobuf")._session()

    assert "Authorization" not in session.headers
    assert session.headers["Accept"] == "application/vnd.github+json"


@responses.activate
def test_track_commit_returns_typed_commit_info_list(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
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
    monkeypatch.setattr(remotes, "CONF", _conf())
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
    monkeypatch.setattr(remotes, "CONF", _conf())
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
    monkeypatch.setattr(remotes, "CONF", _conf())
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


@responses.activate
def test_list_tags_returns_tag_info(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    tag_payload = {
        "name": "v1.0.0",
        "commit": {
            "sha": "abc123",
            "url": "https://api.github.com/repos/apple/swift-protobuf/commits/abc123",
        },
        "zipball_url": "https://api.github.com/repos/apple/swift-protobuf/zipball/refs/tags/v1.0.0",
    }
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/tags",
        json=[tag_payload],
        status=200,
    )

    result = Github(owner="apple", repo="swift-protobuf").list_tags()

    assert result == [
        TagInfo(
            name="v1.0.0",
            sha="abc123",
            url="https://api.github.com/repos/apple/swift-protobuf/commits/abc123",
            raw=tag_payload,
        )
    ]


@responses.activate
def test_get_latest_tag_returns_first_github_tag(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/tags",
        json=[
            {
                "name": "v2.0.0",
                "commit": {"sha": "def456", "url": "https://example.test/def456"},
            },
            {
                "name": "v1.0.0",
                "commit": {"sha": "abc123", "url": "https://example.test/abc123"},
            },
        ],
        status=200,
    )

    result = Github(owner="apple", repo="swift-protobuf").get_latest_tag()

    assert result.name == "v2.0.0"
    assert result.sha == "def456"


@responses.activate
def test_get_tag_uses_exact_git_ref_and_raises_http_errors(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/git/ref/tags/v1.0.0",
        json={
            "ref": "refs/tags/v1.0.0",
            "object": {"sha": "abc123", "url": "https://example.test/abc123"},
        },
        status=200,
    )
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/git/ref/tags/missing",
        json={"message": "Not Found"},
        status=404,
    )
    github = Github(owner="apple", repo="swift-protobuf")

    assert github.get_tag("v1.0.0") == TagInfo(
        name="v1.0.0",
        sha="abc123",
        url="https://example.test/abc123",
        raw={
            "ref": "refs/tags/v1.0.0",
            "object": {"sha": "abc123", "url": "https://example.test/abc123"},
        },
    )
    with pytest.raises(requests.HTTPError):
        github.get_tag("missing")


def test_get_tag_raises_for_empty_tag() -> None:
    with pytest.raises(ValueError):
        Github(owner="apple", repo="swift-protobuf").get_tag("")


def test_get_latest_tag_raises_for_empty_tag_list(monkeypatch) -> None:
    monkeypatch.setattr(Github, "list_tags", lambda self: [])

    with pytest.raises(ValueError):
        Github(owner="apple", repo="swift-protobuf").get_latest_tag()


def _release_payload(*, draft: bool = False, prerelease: bool = False) -> dict[str, object]:
    return {
        "id": 42,
        "tag_name": "v1.0.0",
        "name": "Version 1",
        "url": "https://api.github.com/repos/apple/swift-protobuf/releases/42",
        "html_url": "https://github.com/apple/swift-protobuf/releases/tag/v1.0.0",
        "created_at": "2026-07-03T00:00:00Z",
        "published_at": "2026-07-04T00:00:00Z",
        "draft": draft,
        "prerelease": prerelease,
        "assets": [
            {
                "id": 7,
                "name": "tool.tar.gz",
                "size": 1234,
                "browser_download_url": "https://example.test/tool.tar.gz",
                "content_type": "application/gzip",
                "created_at": "2026-07-03T00:00:00Z",
                "updated_at": "2026-07-04T00:00:00Z",
            }
        ],
    }


def _expected_release(payload: dict[str, object], classification: str) -> ReleaseInfo:
    return ReleaseInfo(
        id=42,
        tag_name="v1.0.0",
        name="Version 1",
        url="https://github.com/apple/swift-protobuf/releases/tag/v1.0.0",
        created_at="2026-07-03T00:00:00Z",
        published_at="2026-07-04T00:00:00Z",
        classification=classification,
        assets=(
            AssetInfo(
                id=7,
                name="tool.tar.gz",
                size=1234,
                download_url="https://example.test/tool.tar.gz",
                content_type="application/gzip",
                created_at="2026-07-03T00:00:00Z",
                updated_at="2026-07-04T00:00:00Z",
                raw=payload["assets"][0],  # type: ignore[index]
            ),
        ),
        raw=payload,
    )


@responses.activate
def test_list_releases_classifies_release_metadata(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    stable = _release_payload()
    prerelease = _release_payload(prerelease=True)
    draft = _release_payload(draft=True)
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases",
        json=[stable, prerelease, draft],
        status=200,
    )

    result = Github(owner="apple", repo="swift-protobuf").list_releases()

    assert result == [
        _expected_release(stable, "stable"),
        _expected_release(prerelease, "prerelease"),
        _expected_release(draft, "draft"),
    ]


@responses.activate
def test_get_latest_release_uses_github_latest_release(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    payload = _release_payload()
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/latest",
        json=payload,
        status=200,
    )

    result = Github(owner="apple", repo="swift-protobuf").get_latest_release()

    assert result == _expected_release(payload, "stable")


@responses.activate
def test_get_release_uses_exact_release_tag_and_raises_http_errors(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    payload = _release_payload()
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/tags/v1.0.0",
        json=payload,
        status=200,
    )
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/tags/missing",
        json={"message": "Not Found"},
        status=404,
    )
    github = Github(owner="apple", repo="swift-protobuf")

    assert github.get_release("v1.0.0") == _expected_release(payload, "stable")
    with pytest.raises(requests.HTTPError):
        github.get_release("missing")


def test_get_release_raises_for_empty_tag() -> None:
    with pytest.raises(ValueError):
        Github(owner="apple", repo="swift-protobuf").get_release("")


@responses.activate
def test_download_asset_prefers_release_asset_by_content_type(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = [
        {
            "id": 8,
            "name": "tool-linux",
            "size": 10,
            "browser_download_url": "https://example.test/tool-linux",
            "content_type": "application/gzip",
            "created_at": "2026-07-03T00:00:00Z",
            "updated_at": "2026-07-04T00:00:00Z",
        }
    ]
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/latest",
        json=payload,
        status=200,
    )
    responses.get("https://example.test/tool-linux", body=b"asset-data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset(None, ".tar.gz")

    assert isinstance(result, DownloadInfo)
    assert result.path == tmp_path / "apple" / "swift-protobuf" / "v1.0.0" / "tool-linux"
    assert result.path.read_bytes() == b"asset-data"
    assert result.source == "asset"
    assert result.source_url == "https://example.test/tool-linux"
    assert result.filename == "tool-linux"
    assert result.size == len(b"asset-data")
    assert result.asset is not None
    assert result.asset.name == "tool-linux"
    assert result.release.tag_name == "v1.0.0"


@responses.activate
def test_download_asset_matches_asset_by_suffix_when_content_type_does_not_match(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = [
        {
            "id": 9,
            "name": "tool.zip",
            "size": 8,
            "browser_download_url": "https://example.test/tool.zip",
            "content_type": "application/octet-stream",
            "created_at": "2026-07-03T00:00:00Z",
            "updated_at": "2026-07-04T00:00:00Z",
        }
    ]
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/tags/v1.0.0",
        json=payload,
        status=200,
    )
    responses.get("https://example.test/tool.zip", body=b"zip-data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", "zip")

    assert result.path == tmp_path / "apple" / "swift-protobuf" / "v1.0.0" / "tool.zip"
    assert result.path.read_bytes() == b"zip-data"
    assert result.source == "asset"
    assert result.asset is not None
    assert result.asset.name == "tool.zip"


@responses.activate
def test_download_wheel_asset_matches_by_content_type(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = [
        {
            "id": 12,
            "name": "tool-any-name",
            "size": 10,
            "browser_download_url": "https://example.test/tool-any-name",
            "content_type": "application/x-wheel+zip",
            "created_at": "2026-07-03T00:00:00Z",
            "updated_at": "2026-07-04T00:00:00Z",
        }
    ]
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/latest",
        json=payload,
        status=200,
    )
    responses.get("https://example.test/tool-any-name", body=b"wheel-data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset(None, ".whl")

    assert result.path == tmp_path / "apple" / "swift-protobuf" / "v1.0.0" / "tool-any-name"
    assert result.path.read_bytes() == b"wheel-data"
    assert result.source == "asset"
    assert result.asset is not None
    assert result.asset.name == "tool-any-name"


@responses.activate
def test_download_wheel_asset_matches_by_suffix(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = [
        {
            "id": 13,
            "name": "tool-1.0.0-py3-none-any.whl",
            "size": 10,
            "browser_download_url": "https://example.test/tool.whl",
            "content_type": "application/octet-stream",
            "created_at": "2026-07-03T00:00:00Z",
            "updated_at": "2026-07-04T00:00:00Z",
        }
    ]
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/latest",
        json=payload,
        status=200,
    )
    responses.get("https://example.test/tool.whl", body=b"wheel-data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset(None, ".whl")

    assert result.path == tmp_path / "apple" / "swift-protobuf" / "v1.0.0" / "tool-1.0.0-py3-none-any.whl"
    assert result.path.read_bytes() == b"wheel-data"
    assert result.source == "asset"


@responses.activate
def test_download_asset_falls_back_to_source_archive(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = []
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/tags/v1.0.0",
        json=payload,
        status=200,
    )
    responses.get(
        "https://github.com/apple/swift-protobuf/archive/refs/tags/v1.0.0.zip",
        body=b"archive-data",
        status=200,
    )

    result = Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", ".zip")

    assert result.path == tmp_path / "apple" / "swift-protobuf" / "v1.0.0" / "v1.0.0.zip"
    assert result.path.read_bytes() == b"archive-data"
    assert result.source == "archive"
    assert result.source_url == "https://github.com/apple/swift-protobuf/archive/refs/tags/v1.0.0.zip"
    assert result.asset is None


@responses.activate
def test_download_asset_replaces_slashes_in_tag_directory(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["tag_name"] = "release/v1.0.0"
    payload["assets"] = [
        {
            "id": 9,
            "name": "tool.zip",
            "size": 8,
            "browser_download_url": "https://example.test/tool.zip",
            "content_type": "application/zip",
            "created_at": "2026-07-03T00:00:00Z",
            "updated_at": "2026-07-04T00:00:00Z",
        }
    ]
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/tags/release/v1.0.0",
        json=payload,
        status=200,
    )
    responses.get("https://example.test/tool.zip", body=b"zip-data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset("release/v1.0.0", ".zip")

    assert result.path == tmp_path / "apple" / "swift-protobuf" / "release-v1.0.0" / "tool.zip"
    assert result.path.read_bytes() == b"zip-data"
    assert result.tag_name == "release/v1.0.0"


@responses.activate
def test_download_asset_raises_when_multiple_assets_match(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = [
        {
            "id": 10,
            "name": "tool-a.tar.gz",
            "size": 1,
            "browser_download_url": "https://example.test/tool-a.tar.gz",
            "content_type": "application/gzip",
            "created_at": None,
            "updated_at": None,
        },
        {
            "id": 11,
            "name": "tool-b.tar.gz",
            "size": 1,
            "browser_download_url": "https://example.test/tool-b.tar.gz",
            "content_type": "application/gzip",
            "created_at": None,
            "updated_at": None,
        },
    ]
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/latest",
        json=payload,
        status=200,
    )

    with pytest.raises(ValueError, match="Multiple release assets match"):
        Github(owner="apple", repo="swift-protobuf").download_asset(None, ".tar.gz")


@responses.activate
def test_download_asset_fails_if_destination_exists(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    destination = tmp_path / "apple" / "swift-protobuf" / "v1.0.0"
    destination.mkdir(parents=True)
    (destination / "tool.tar.gz").write_bytes(b"existing")
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/latest",
        json=payload,
        status=200,
    )

    with pytest.raises(FileExistsError):
        Github(owner="apple", repo="swift-protobuf").download_asset(None, ".tar.gz")


@responses.activate
def test_download_asset_raises_when_no_asset_or_archive_matches(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = []
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/latest",
        json=payload,
        status=200,
    )

    with pytest.raises(ValueError, match="No release asset matches"):
        Github(owner="apple", repo="swift-protobuf").download_asset(None, ".exe")


@responses.activate
def test_download_wheel_raises_when_no_asset_matches(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = []
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/latest",
        json=payload,
        status=200,
    )

    with pytest.raises(ValueError, match="No release asset matches"):
        Github(owner="apple", repo="swift-protobuf").download_asset(None, ".whl")
