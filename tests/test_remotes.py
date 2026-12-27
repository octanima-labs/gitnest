import hashlib
import logging
from contextlib import contextmanager

import pytest
import requests
import responses

from gitnest import AssetInfo, CommitInfo, DownloadInfo, Github, ReleaseInfo, Remote, RemoteURLTarget, TagInfo
from gitnest import platforms, remotes
import yaml

from gitnest.digests import ChecksumFileError, DigestConflictError, DigestMismatchError, DigestRequiredError, Verification
from gitnest.platforms import AssetSelectionError, Platform, SelectionInputs
from gitnest.sessions import clear_provider_sessions, get_provider_session

ASSET_API = "https://api.github.com/repos/apple/swift-protobuf/releases/assets"


class _ConfEntry:
    def __init__(self, key: str) -> None:
        self.key = key


class _Conf:
    def __init__(self, **values: object) -> None:
        self._values = {
            "APP_DIR": "~/.gitnest",
            "github.token": None,
            "gitlab.token": None,
            "gitea.token": None,
        } | values
        self._entries = [_ConfEntry(key) for key in self._values]

    def get(self, key: str) -> object:
        return self._values.get(key)


def _conf(**values: object) -> _Conf:
    return _Conf(**values)


@pytest.fixture(autouse=True)
def _linux_host(monkeypatch) -> None:
    monkeypatch.setattr(platforms, "detect_platform", lambda: Platform("linux", "x86_64", "gnu"))
    monkeypatch.setattr(remotes, "host_package_kinds", lambda: frozenset())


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
    assert remote.name == "internal"
    assert remote.url == "https://git.example.test/owner/repo"


def test_custom_github_type_is_an_enterprise_instance(monkeypatch) -> None:
    monkeypatch.setattr(
        remotes,
        "CONF",
        _conf(**{"corp.url": "https://github.corp.test", "corp.provider": "github"}),
    )

    remote = Remote.parse_url("https://github.corp.test/owner/repo")

    assert isinstance(remote, Github)
    assert (remote.provider, remote.name) == ("github", "corp")
    assert remote.api_url == "https://github.corp.test/api/v3"
    assert remote.url == "https://github.corp.test/owner/repo"


def test_builtin_remotes_are_named_after_their_provider() -> None:
    remote = Remote.parse_url("https://github.com/owner/repo")

    assert remote is not None
    assert remote.name == "github"


def test_providers_include_builtins_and_custom_entries(monkeypatch) -> None:
    monkeypatch.setattr(
        remotes,
        "CONF",
        _conf(**{"corp.url": "https://git.corp.test/", "corp.provider": "gitea", "other.token": "x"}),
    )

    registry = remotes.providers()

    assert sorted(registry) == ["corp", "direct", "gitea", "github", "gitlab"]
    assert registry["direct"] == remotes.ProviderInfo(name="direct", type="direct", base_url=None)
    assert registry["corp"] == remotes.ProviderInfo(
        name="corp",
        type="gitea",
        base_url="https://git.corp.test",
        api_url="https://git.corp.test/api/v1",
        token_key="corp.token",
    )
    assert registry["github"] == remotes.ProviderInfo(
        name="github",
        type="github",
        base_url="https://github.com",
        api_url="https://api.github.com",
        token_key="github.token",
        token_env=("GH_TOKEN", "GITHUB_TOKEN"),
    )
    assert registry["gitlab"].token_env == ("GITLAB_TOKEN",)
    assert registry["gitea"].token_env == ()
    assert isinstance(remotes.remote_for("github", "o", "r"), Github)
    corp = remotes.remote_for("corp", "o", "r")
    assert not isinstance(corp, Github)
    assert (corp.name, corp.provider) == ("corp", "gitea")


def test_config_entry_named_direct_stays_builtin(monkeypatch) -> None:
    monkeypatch.setattr(
        remotes,
        "CONF",
        _conf(**{"direct.url": "https://downloads.example.test", "direct.provider": "gitea"}),
    )

    registry = remotes.providers()

    assert registry["direct"] == remotes.ProviderInfo(name="direct", type="direct", base_url=None)
    with pytest.raises(ValueError, match="No provider is configured for host downloads.example.test"):
        Remote.parse_url("https://downloads.example.test/acme/tool")


def test_urls_never_resolve_to_direct(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"corp.url": "https://git.corp.test", "corp.provider": "gitea"}))

    with pytest.raises(ValueError, match="sourceforge.net"):
        Remote.parse_url("https://sourceforge.net/projects/tool")
    remote = Remote.parse_url("https://git.corp.test/o/r")
    assert remote is not None
    assert remote.name == "corp"


def test_parse_target_direct_provider(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    target = Remote.parse_target("direct/acme/tool/1.2")

    assert not isinstance(target.remote, Github)
    assert (target.remote.name, target.remote.provider, target.tag) == ("direct", "direct", "1.2")
    assert target.remote._repo_path() == ("acme", "tool")


def test_require_release_support_explains_manual_install_for_direct(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    direct = remotes.remote_for("direct", "acme", "tool")

    with pytest.raises(ValueError, match="direct apps are downloaded manually and have no forge to query") as excinfo:
        remotes.require_release_support(direct, "Download")

    assert "gitnest install --untrusted --from direct/acme/tool/TAG PATH" in str(excinfo.value)


def test_require_release_support_names_unsupported_provider(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    github = remotes.remote_for("github", "o", "r")

    assert remotes.require_release_support(github, "Download") is github
    with pytest.raises(ValueError, match="Download is not implemented for provider: gitea"):
        remotes.require_release_support(remotes.remote_for("gitea", "o", "r"), "Download")


def test_bin_is_a_valid_custom_provider_name(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"bin.url": "https://x.test", "bin.provider": "gitea"}))

    info = remotes.providers()["bin"]
    assert (info.name, info.type, info.base_url) == ("bin", "gitea", "https://x.test")


@pytest.mark.parametrize("name", ["corp\\x"])
def test_invalid_custom_provider_names_are_rejected(monkeypatch, name: str) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{f"{name}.url": "https://x.test", f"{name}.provider": "gitea"}))

    with pytest.raises(ValueError, match="Invalid custom provider name"):
        remotes.providers()


def test_remote_for_unknown_provider_lists_known_names(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    with pytest.raises(ValueError, match="Known providers: direct, gitea, github, gitlab"):
        remotes.remote_for("bitbucket", "o", "r")


def test_parse_commit_url_returns_target() -> None:
    target = Remote.parse_commit_url(
        "https://github.com/apple/swift-protobuf/commit/abc123?diff=split#files"
    )

    assert isinstance(target.remote, Github)
    assert target.remote.url == "https://github.com/apple/swift-protobuf"
    assert target.commit_id == "abc123"


@pytest.mark.parametrize(
    ("filename", "ext"),
    [
        ("tool.tar.gz", ".tar.gz"),
        ("tool.TAR.XZ", ".TAR.XZ"),
        ("tool-x86_64.tar.bz2", ".tar.bz2"),
        ("tool.tar.zst", ".tar.zst"),
        ("tool.zip", ".zip"),
        ("tool", None),
    ],
)
def test_ext_from_filename_recognizes_compound_extensions(filename: str, ext: str | None) -> None:
    assert Remote._ext_from_filename(filename) == ext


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
    ("text", "tag", "ext", "pattern"),
    [
        ("github/octanima/bigit", None, None, None),
        ("github/octanima/bigit/v7.0.0", "v7.0.0", None, None),
        ("github/octanima/bigit/cli/v1.2.0/.zip", "cli/v1.2.0", ".zip", None),
        ("github/octanima/bigit/.AppImage", None, ".AppImage", None),
        ("github/octanima/bigit/latest", "latest", None, None),
        ("github/octanima/bigit/v7.0.0/*musl*.tar.gz", "v7.0.0", None, "*musl*.tar.gz"),
        ("github/octanima/bigit/tool-[ab].zip", None, None, "tool-[ab].zip"),
        ("github/octanima/bigit/v1?", None, None, "v1?"),
        ("github/octanima/bigit/*", None, None, None),
        ("github/octanima/.github/v1", "v1", None, None),
    ],
)
def test_parse_target_release_forms(
    monkeypatch, text: str, tag: str | None, ext: str | None, pattern: str | None
) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    target = Remote.parse_target(text)

    assert isinstance(target.remote, Github)
    assert target.remote.name == "github"
    assert target.kind == "release"
    assert (target.tag, target.ext, target.pattern) == (tag, ext, pattern)
    assert target.latest is (tag is None)


def test_parse_target_keeps_urls(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    target = Remote.parse_target("https://github.com/apple/swift-protobuf/releases/tag/v1.0.0")

    assert (target.kind, target.tag) == ("release", "v1.0.0")


@pytest.mark.parametrize("value", ["C:\\Apps\\tool.zip", "github/o/r", "./tool.zip", "/tmp/tool.zip"])
def test_is_url_rejects_paths_and_targets(value: str) -> None:
    assert not Remote.is_url(value)


def test_parse_target_custom_provider(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"corp.url": "https://git.corp.test", "corp.provider": "gitea"}))

    target = Remote.parse_target("corp/owner/repo/v1")

    assert not isinstance(target.remote, Github)
    assert (target.remote.name, target.remote.provider, target.tag) == ("corp", "gitea", "v1")


def test_parse_target_missing_provider_suggests_github(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    with pytest.raises(ValueError, match="Known providers: direct, gitea, github, gitlab") as excinfo:
        Remote.parse_target("OWNER/REPO")

    assert "github/OWNER/REPO" in str(excinfo.value)


@pytest.mark.parametrize(
    "text",
    [
        "github/OWNER",
        "github/OWNER/REPO/.zip/v1.0.0",
        "github/OWNER/REPO/*/v1.0.0",
        "github//REPO",
        "github/OWNER/REPO/",
        "github/OWNER/../v1",
        "github/OWNER/REPO/./v1",
    ],
)
def test_parse_target_rejects_malformed_targets(monkeypatch, text: str) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    with pytest.raises(ValueError, match=r"PROVIDER/OWNER/REPO\[/TAG\]\[/SELECTOR\]"):
        Remote.parse_target(text)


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


def test_github_instances_share_provider_session_without_credentials(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"github.token": "secret"}))

    first = Github(owner="apple", repo="swift-protobuf")
    second = Github(owner="octanima-labs", repo="gitnest")

    assert first._session() is second._session()
    assert first._session() is get_provider_session("github")
    assert "Authorization" not in first._session().headers


def test_instances_of_one_type_use_separate_sessions(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"corp.url": "https://ghe.test", "corp.provider": "github"}))

    corp = remotes.remote_for("corp", "o", "r")

    assert corp._session() is get_provider_session("corp")
    assert corp._session() is not Github(owner="o", repo="r")._session()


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
                "url": f"{ASSET_API}/tool.tar.gz",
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
            "url": f"{ASSET_API}/tool-linux",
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
    responses.get(f"{ASSET_API}/tool-linux", body=b"asset-data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset(None, ".tar.gz")

    assert isinstance(result, DownloadInfo)
    assert result.path == tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "tool-linux"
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
            "url": f"{ASSET_API}/tool.zip",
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
    responses.get(f"{ASSET_API}/tool.zip", body=b"zip-data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", "zip")

    assert result.path == tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "tool.zip"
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
            "url": f"{ASSET_API}/tool-any-name",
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
    responses.get(f"{ASSET_API}/tool-any-name", body=b"wheel-data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset(None, ".whl")

    assert result.path == tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "tool-any-name"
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
            "url": f"{ASSET_API}/tool.whl",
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
    responses.get(f"{ASSET_API}/tool.whl", body=b"wheel-data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset(None, ".whl")

    assert result.path == tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "tool-1.0.0-py3-none-any.whl"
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
        "https://api.github.com/repos/apple/swift-protobuf/zipball/refs/tags/v1.0.0",
        body=b"archive-data",
        status=200,
    )

    result = Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", ".zip")

    assert result.path == tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "v1.0.0.zip"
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
            "url": f"{ASSET_API}/tool.zip",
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
    responses.get(f"{ASSET_API}/tool.zip", body=b"zip-data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset("release/v1.0.0", ".zip")

    assert result.path == tmp_path / "github" / "apple" / "swift-protobuf" / "release-v1.0.0" / "tool.zip"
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
            "url": f"{ASSET_API}/tool-a.tar.gz",
            "content_type": "application/gzip",
            "created_at": None,
            "updated_at": None,
        },
        {
            "id": 11,
            "name": "tool-b.tar.gz",
            "size": 1,
            "browser_download_url": "https://example.test/tool-b.tar.gz",
            "url": f"{ASSET_API}/tool-b.tar.gz",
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
    destination = tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0"
    destination.mkdir(parents=True)
    (destination / "tool.tar.gz").write_bytes(b"existing")
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/latest",
        json=payload,
        status=200,
    )

    with pytest.raises(FileExistsError, match=r"Download destination already exists: .*tool\.tar\.gz\. Install it with"):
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


def _asset_payload(asset_id: int, name: str, size: int = 4, content_type: str = "application/octet-stream") -> dict:
    return {
        "id": asset_id,
        "name": name,
        "size": size,
        "browser_download_url": f"https://example.test/{name}",
        "url": f"{ASSET_API}/{name}",
        "content_type": content_type,
        "created_at": None,
        "updated_at": None,
    }


def _multi_platform_payload() -> dict[str, object]:
    payload = _release_payload()
    payload["assets"] = [
        _asset_payload(1, "tool-x86_64-unknown-linux-gnu.tar.gz"),
        _asset_payload(2, "tool-aarch64-apple-darwin.tar.gz"),
        _asset_payload(3, "tool-x86_64-pc-windows-msvc.zip"),
        _asset_payload(4, "tool-x86_64-unknown-linux-gnu.tar.gz.sha256"),
    ]
    return payload


LATEST_URL = "https://api.github.com/repos/apple/swift-protobuf/releases/latest"
LINUX_TOOL = "tool-x86_64-unknown-linux-gnu.tar.gz"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _linux_sidecar(data: bytes = b"data") -> None:
    """Serve the per-asset checksum file of the multi-platform release's Linux asset."""
    responses.get(f"{ASSET_API}/{LINUX_TOOL}.sha256", body=f"{_sha(data)}  {LINUX_TOOL}\n")


@responses.activate
def test_download_asset_selects_host_platform_without_ext(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    responses.get(LATEST_URL, json=_multi_platform_payload(), status=200)
    _linux_sidecar()
    responses.get(f"{ASSET_API}/tool-x86_64-unknown-linux-gnu.tar.gz", body=b"data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset()

    assert result.filename == "tool-x86_64-unknown-linux-gnu.tar.gz"
    assert result.reused is False
    assert result.selection == SelectionInputs(os="linux", arch="x86_64", libc="gnu", ext=None, filters=(), channel="stable")


@responses.activate
def test_download_asset_uses_platform_override_and_filters(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    responses.get(LATEST_URL, json=_multi_platform_payload(), status=200)
    responses.get(f"{ASSET_API}/tool-aarch64-apple-darwin.tar.gz", body=b"data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset(
        platform=Platform("macos", "arm64"),
        filters=["^debug"],
    )

    assert result.filename == "tool-aarch64-apple-darwin.tar.gz"
    assert result.selection is not None
    assert result.selection.filters == ("^debug",)


@responses.activate
def test_download_exact_asset_among_siblings(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/tags/v1.0.0",
        json=_multi_platform_payload(),
        status=200,
    )
    responses.get(f"{ASSET_API}/tool-aarch64-apple-darwin.tar.gz", body=b"data", status=200)

    result = Github(owner="apple", repo="swift-protobuf").download_asset(
        "v1.0.0", filename="tool-aarch64-apple-darwin.tar.gz"
    )

    assert result.path == tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "tool-aarch64-apple-darwin.tar.gz"


@responses.activate
def test_download_missing_named_asset_reports_file_and_tag(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/tags/v1.0.0",
        json=_multi_platform_payload(),
        status=200,
    )

    with pytest.raises(ValueError, match="Release v1.0.0 has no asset named missing.zip"):
        Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", filename="missing.zip")


def test_exact_filename_rejects_selection_options() -> None:
    with pytest.raises(ValueError, match="cannot be combined"):
        Github(owner="apple", repo="swift-protobuf").resolve_asset("v1.0.0", ".zip", filename="tool.zip")


@responses.activate
def test_download_tie_raises_without_chooser_and_uses_chooser(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = [_asset_payload(1, "tool-linux-a.tar.gz"), _asset_payload(2, "tool-linux-b.tar.gz")]
    responses.get(LATEST_URL, json=payload, status=200)
    responses.get(f"{ASSET_API}/tool-linux-b.tar.gz", body=b"data", status=200)
    github = Github(owner="apple", repo="swift-protobuf")

    with pytest.raises(AssetSelectionError, match="tool-linux-a.tar.gz"):
        github.download_asset()
    result = github.download_asset(choose=lambda candidates: candidates[1])

    assert result.filename == "tool-linux-b.tar.gz"


@responses.activate
def test_download_reuses_existing_file_with_matching_size(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    responses.get(LATEST_URL, json=_multi_platform_payload(), status=200)
    _linux_sidecar(b"four")
    destination = tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0"
    destination.mkdir(parents=True)
    (destination / "tool-x86_64-unknown-linux-gnu.tar.gz").write_bytes(b"four")

    result = Github(owner="apple", repo="swift-protobuf").download_asset(reuse=True)

    assert result.reused is True
    assert result.path.read_bytes() == b"four"
    assert [call.request.url for call in responses.calls] == [LATEST_URL, f"{ASSET_API}/{LINUX_TOOL}.sha256"]
    assert result.verification == Verification("verified", "checksum-file", f"{LINUX_TOOL}.sha256", _sha(b"four"))


@responses.activate
def test_download_reuse_rejects_size_mismatch(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    responses.get(LATEST_URL, json=_multi_platform_payload(), status=200)
    _linux_sidecar()
    destination = tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0"
    destination.mkdir(parents=True)
    partial = destination / "tool-x86_64-unknown-linux-gnu.tar.gz"
    partial.write_bytes(b"x")

    with pytest.raises(FileExistsError, match="does not match the release asset size") as exc:
        Github(owner="apple", repo="swift-protobuf").download_asset(reuse=True)
    assert str(partial) in str(exc.value)


@responses.activate
def test_latest_download_without_releases_reports_no_releases(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    responses.get(LATEST_URL, json={"message": "Not Found"}, status=404)
    responses.get("https://api.github.com/repos/apple/swift-protobuf/releases", json=[])

    with pytest.raises(ValueError, match="has no published releases") as exc:
        Github(owner="apple", repo="swift-protobuf").download_asset()
    assert "github/apple/swift-protobuf/TAG" in str(exc.value)


@responses.activate
def test_source_archive_requested_ignores_matching_release_assets(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = [_asset_payload(1, "tool-linux.zip")]
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/tags/v1.0.0",
        json=payload,
        status=200,
    )
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/zipball/refs/tags/v1.0.0",
        body=b"archive",
        status=200,
    )

    result = Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", ".zip", source_archive=True)

    assert result.source == "archive"
    assert result.filename == "v1.0.0.zip"


@responses.activate
def test_download_with_ext_does_not_fall_back_when_kind_exists_for_other_platforms(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = [_asset_payload(1, "tool-windows-amd64.zip")]
    responses.get(LATEST_URL, json=payload, status=200)

    with pytest.raises(AssetSelectionError, match="No release asset fits linux/x86_64"):
        Github(owner="apple", repo="swift-protobuf").download_asset(None, ".zip")


@responses.activate
def test_resolve_asset_report_lists_every_asset(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(LATEST_URL, json=_multi_platform_payload(), status=200)

    resolution = Github(owner="apple", repo="swift-protobuf").resolve_asset()
    report = resolution.report()

    assert resolution.outcome == "selected"
    assert report["release"] == "v1.0.0"
    assert report["platform"] == {"os": "linux", "arch": "x86_64", "libc": "gnu"}
    assert report["selected"] == "tool-x86_64-unknown-linux-gnu.tar.gz"
    statuses = {item["name"]: (item["status"], item["reason"]) for item in report["assets"]}
    assert statuses["tool-x86_64-unknown-linux-gnu.tar.gz"] == ("selected", None)
    assert statuses["tool-aarch64-apple-darwin.tar.gz"] == ("excluded", "built for macos")
    assert statuses["tool-x86_64-unknown-linux-gnu.tar.gz.sha256"] == ("excluded", "checksum or signature file")


def _joplin_payload() -> dict:
    payload = _release_payload()
    payload["assets"] = [
        _asset_payload(1, "Joplin-3.7.24.AppImage"),
        _asset_payload(2, "Joplin-Setup-3.7.24.exe"),
        _asset_payload(3, "JoplinPortable.exe"),
        _asset_payload(4, "latest.yml"),
    ]
    return payload


@responses.activate
def test_dry_run_on_windows_lists_the_excluded_installer(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(LATEST_URL, json=_joplin_payload(), status=200)
    github = Github(owner="apple", repo="swift-protobuf")

    report = github.resolve_asset(platform=Platform("windows", "x86_64")).report()

    assert report["selected"] == "JoplinPortable.exe"
    statuses = {item["name"]: (item["status"], item["reason"]) for item in report["assets"]}
    assert statuses["Joplin-Setup-3.7.24.exe"] == ("excluded", platforms.WINDOWS_INSTALLER_REASON)


@responses.activate
@pytest.mark.parametrize(
    ("kwargs", "selected"),
    [
        ({"pattern": "*Setup*.exe"}, "Joplin-Setup-3.7.24.exe"),
        ({"filename": "Joplin-Setup-3.7.24.exe"}, "Joplin-Setup-3.7.24.exe"),
    ],
)
def test_requested_installer_is_selected(monkeypatch, kwargs, selected) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(LATEST_URL, json=_joplin_payload(), status=200)
    platform = None if "filename" in kwargs else Platform("windows", "x86_64")

    report = Github(owner="apple", repo="swift-protobuf").resolve_asset(platform=platform, **kwargs).report()

    assert report["selected"] == selected


@responses.activate
def test_pattern_never_falls_back_to_source_archive(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = []
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/tags/v1.0.0",
        json=payload,
        status=200,
    )

    resolution = Github(owner="apple", repo="swift-protobuf").resolve_asset("v1.0.0", pattern="*.zip")

    assert resolution.outcome == "no_match"
    assert resolution.source_url is None
    with pytest.raises(AssetSelectionError, match=r"pattern \*\.zip"):
        Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", pattern="*.zip")


@responses.activate
def test_resolve_asset_report_shows_pattern_exclusions(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(LATEST_URL, json=_multi_platform_payload(), status=200)

    resolution = Github(owner="apple", repo="swift-protobuf").resolve_asset(pattern="*gnu*")
    report = resolution.report()

    assert report["pattern"] == "*gnu*"
    assert report["selected"] == "tool-x86_64-unknown-linux-gnu.tar.gz"
    assert resolution.inputs.pattern == "*gnu*"
    statuses = {item["name"]: (item["status"], item["reason"]) for item in report["assets"]}
    assert statuses["tool-aarch64-apple-darwin.tar.gz"] == ("excluded", "does not match pattern *gnu*")


def test_pattern_cannot_name_an_exact_file_or_source_archive(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    github = Github(owner="apple", repo="swift-protobuf")

    with pytest.raises(ValueError, match="pattern"):
        github.resolve_asset("v1", filename="tool.zip", pattern="*.zip")
    with pytest.raises(ValueError, match="pattern"):
        github.resolve_asset("v1", ".zip", source_archive=True, pattern="*.zip")


ARCHIVE_URL = "https://github.com/apple/swift-protobuf/archive/refs/tags/v1.0.0.zip"
ZIPBALL_URL = "https://api.github.com/repos/apple/swift-protobuf/zipball/refs/tags/v1.0.0"


def _archive_release() -> None:
    payload = _release_payload()
    payload["assets"] = []
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/releases/tags/v1.0.0",
        json=payload,
        status=200,
    )


def _archive_path(tmp_path):
    return tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "v1.0.0.zip"


def _broken_stream(error: BaseException):
    original = requests.Response.iter_content

    def iter_content(self, chunk_size=1, decode_unicode=False):
        if self.url != ZIPBALL_URL:
            yield from original(self, chunk_size, decode_unicode)
            return
        yield b"first-half"
        raise error

    return iter_content


@responses.activate
def test_download_streams_large_content_with_progress(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _archive_release()
    body = bytes(range(256)) * (3 * remotes.DOWNLOAD_CHUNK_SIZE // 256 + 7)
    responses.get(ZIPBALL_URL, body=body, status=200, auto_calculate_content_length=True)
    recorded: list[tuple[str, int | None, int, bool]] = []

    @contextmanager
    def progress(description, total, *, cancellable=False):
        received = [0]
        yield lambda count: received.__setitem__(0, received[0] + count)
        recorded.append((description, total, received[0], cancellable))

    monkeypatch.setattr(remotes.ui, "progress_bytes", progress)

    result = Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", ".zip")

    assert result.path.read_bytes() == body
    assert recorded == [("v1.0.0.zip", len(body), len(body), True)]
    assert list(result.path.parent.iterdir()) == [result.path]


@pytest.mark.parametrize("error", [requests.ConnectionError("dropped"), KeyboardInterrupt()])
@responses.activate
def test_interrupted_download_leaves_no_file(monkeypatch, tmp_path, error) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _archive_release()
    responses.get(ZIPBALL_URL, body=b"archive-data", status=200)
    monkeypatch.setattr(requests.Response, "iter_content", _broken_stream(error))

    with pytest.raises(type(error)):
        Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", ".zip")

    assert list(_archive_path(tmp_path).parent.iterdir()) == []


@responses.activate
def test_rerun_after_interrupted_download_downloads_again(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _archive_release()
    responses.get(ZIPBALL_URL, body=b"archive-data", status=200)
    github = Github(owner="apple", repo="swift-protobuf")
    with monkeypatch.context() as patch:
        patch.setattr(requests.Response, "iter_content", _broken_stream(requests.ConnectionError("dropped")))
        with pytest.raises(requests.ConnectionError):
            github.download_asset("v1.0.0", ".zip", reuse=True)

    result = github.download_asset("v1.0.0", ".zip", reuse=True)

    assert result.reused is False
    assert result.path.read_bytes() == b"archive-data"


@responses.activate
def test_download_leaves_other_partial_files_alone(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _archive_release()
    responses.get(ZIPBALL_URL, body=b"archive-data", status=200)
    other = _archive_path(tmp_path).with_name("v1.0.0.zip.part")
    other.parent.mkdir(parents=True)
    other.write_bytes(b"another-download-in-progress")

    result = Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", ".zip")

    assert result.path.read_bytes() == b"archive-data"
    assert other.read_bytes() == b"another-download-in-progress"
    assert sorted(path.name for path in other.parent.iterdir()) == ["v1.0.0.zip", "v1.0.0.zip.part"]


@responses.activate
def test_download_logs_selection_and_result(monkeypatch, tmp_path, caplog) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    responses.get(LATEST_URL, json=_multi_platform_payload(), status=200)
    _linux_sidecar()
    responses.get(f"{ASSET_API}/tool-x86_64-unknown-linux-gnu.tar.gz", body=b"data", status=200)
    caplog.set_level(logging.DEBUG, logger="gitnest")

    result = Github(owner="apple", repo="swift-protobuf").download_asset()

    messages = [record.getMessage() for record in caplog.records]
    assert f"GET {LATEST_URL}" in messages
    assert "Selected tool-x86_64-unknown-linux-gnu.tar.gz for linux/x86_64 (gnu)" in messages
    assert f"Downloaded tool-x86_64-unknown-linux-gnu.tar.gz to {result.path}" in messages
    assert messages.index(f"GET {LATEST_URL}") < messages.index(f"Downloaded tool-x86_64-unknown-linux-gnu.tar.gz to {result.path}")


# --- provider instances, hosts, credentials ------------------------------------

GHE = {"corp.url": "https://ghe.example.test", "corp.provider": "github"}
GHE_API = "https://ghe.example.test/api/v3/repos/o/r"


def test_custom_api_url_overrides_default(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**GHE, **{"corp.api_url": "https://api.ghe.example.test/"}))

    info = remotes.providers()["corp"]

    assert info.api_url == "https://api.ghe.example.test"
    assert info.token_key == "corp.token"


@pytest.mark.parametrize(("kind", "path"), [("github", "/api/v3"), ("gitlab", "/api/v4"), ("gitea", "/api/v1")])
def test_custom_api_url_defaults_per_type(monkeypatch, kind: str, path: str) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"corp.url": "https://forge.test/x/", "corp.provider": kind}))

    assert remotes.providers()["corp"].api_url == f"https://forge.test/x{path}"


def test_unknown_provider_type_names_the_entry(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"corp.url": "https://x.test", "corp.provider": "bitbucket"}))

    with pytest.raises(ValueError, match="'corp'") as excinfo:
        Remote.parse_target("corp/o/r")

    assert "github, gitlab, gitea" in str(excinfo.value)


def test_unimplemented_custom_type_stays_a_plain_remote(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"corp.url": "https://x.test", "corp.provider": "gitea"}))

    remote = remotes.remote_for("corp", "o", "r")

    assert not isinstance(remote, remotes.ReleaseRemote)
    with pytest.raises(ValueError, match="not implemented for provider: corp"):
        remotes.require_release_support(remote, "Download")


@pytest.mark.parametrize(
    ("url", "name"),
    [
        ("https://github.com/o/r", "github"),
        ("https://www.github.com/o/r", "github"),
        ("http://github.com/o/r", "github"),
        ("https://gitlab.com/o/r", "gitlab"),
        ("https://gitea.com/o/r", "gitea"),
    ],
)
def test_builtin_hosts_resolve_exactly(monkeypatch, url: str, name: str) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    remote = Remote.parse_url(url)

    assert remote is not None
    assert (remote.name, remote._repo_path()) == (name, ("o", "r"))


@pytest.mark.parametrize(
    ("url", "name", "provider"),
    [
        ("https://gitlab.gnome.org/GNOME/gtk", "gnome", "provider: gitlab"),
        ("https://github.corp.test/o/r", "corp", "provider: github"),
        ("https://salsa.debian.org/o/r", "debian", "provider: TYPE"),
    ],
)
def test_unknown_hosts_show_a_provider_snippet(monkeypatch, url: str, name: str, provider: str) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    with pytest.raises(ValueError, match="No provider is configured for host") as excinfo:
        Remote.parse_url_target(url)

    message = str(excinfo.value)
    assert f"\n{name}:\n" in message
    assert f"url: {url.rsplit('/', 2)[0]}" in message
    assert provider in message


def test_custom_provider_with_path_prefix_takes_the_longest_match(monkeypatch) -> None:
    monkeypatch.setattr(
        remotes,
        "CONF",
        _conf(
            **{
                "root.url": "https://git.example.test",
                "root.provider": "gitea",
                "corp.url": "https://git.example.test/forge",
                "corp.provider": "github",
            }
        ),
    )

    forge = Remote.parse_url_target("https://git.example.test/forge/OWNER/REPO/releases/tag/v1")
    root = Remote.parse_url("https://git.example.test/OWNER/REPO")

    assert isinstance(forge.remote, Github)
    assert (forge.remote.name, forge.remote._repo_path(), forge.tag) == ("corp", ("OWNER", "REPO"), "v1")
    assert root is not None and root.name == "root"


def test_custom_provider_requires_the_same_scheme_and_port(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"corp.url": "https://git.example.test:8443", "corp.provider": "gitea"}))

    assert Remote.parse_url("https://git.example.test:8443/o/r") is not None
    with pytest.raises(ValueError, match="No provider is configured"):
        Remote.parse_url("https://git.example.test/o/r")
    with pytest.raises(ValueError, match="No provider is configured"):
        Remote.parse_url("http://git.example.test:8443/o/r")


@pytest.mark.parametrize(
    ("url", "kind", "tag", "filename"),
    [
        ("https://ghe.example.test/o/r", "repo", None, None),
        ("https://ghe.example.test/o/r/releases/latest", "release", None, None),
        ("https://ghe.example.test/o/r/releases/tag/v1", "release", "v1", None),
        ("https://ghe.example.test/o/r/tree/v1", "tag", "v1", None),
        ("https://ghe.example.test/o/r/releases/download/v1/tool.zip", "asset", "v1", "tool.zip"),
        ("https://ghe.example.test/o/r/archive/refs/tags/v1.tar.gz", "archive", "v1", None),
        ("https://ghe.example.test/o/r/commit/abc", "commit", None, None),
    ],
)
def test_enterprise_urls_use_the_github_grammar(monkeypatch, url: str, kind: str, tag, filename) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**GHE))

    target = Remote.parse_url_target(url)

    assert isinstance(target.remote, Github)
    assert target.remote.name == "corp"
    assert (target.kind, target.tag, target.filename) == (kind, tag, filename)


def test_unimplemented_types_parse_urls_as_repositories(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    target = Remote.parse_url_target("https://gitea.com/o/r/releases/tag/v1")

    assert (target.remote.name, target.kind) == ("gitea", "repo")
    with pytest.raises(ValueError, match="Commit tracking is not implemented for provider: gitea"):
        Remote.parse_commit_url("https://gitea.com/o/r/commit/abc")


@responses.activate
def test_enterprise_commit_url_is_tracked_on_its_instance(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**GHE, **{"corp.token": "corp-secret"}))
    responses.get(
        f"{GHE_API}/commits/abc",
        json={"sha": "abc", "commit": {"message": "m", "author": {"date": "d"}}},
    )

    [commit] = Remote.track_commit_url("https://ghe.example.test/o/r/commit/abc")

    assert commit.sha == "abc"
    assert responses.calls[0].request.headers["Authorization"] == "Bearer corp-secret"


@responses.activate
def test_github_token_is_sent_to_the_api_only(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path, **{"github.token": "secret"}))
    payload = _release_payload()
    payload["assets"] = [_asset_payload(1, "tool-x86_64-unknown-linux-gnu.tar.gz")]
    responses.get(LATEST_URL, json=payload)
    responses.get(
        f"{ASSET_API}/tool-x86_64-unknown-linux-gnu.tar.gz",
        status=302,
        headers={"Location": "https://objects.example.test/blob"},
    )
    responses.get("https://objects.example.test/blob", body=b"data")

    Github(owner="apple", repo="swift-protobuf").download_asset()

    api, asset, blob = (call.request for call in responses.calls)
    assert api.headers["Authorization"] == "Bearer secret"
    assert api.headers["Accept"] == "application/vnd.github+json"
    assert asset.headers["Authorization"] == "Bearer secret"
    assert asset.headers["Accept"] == "application/octet-stream"
    assert "Authorization" not in blob.headers


@responses.activate
def test_tokens_stay_with_their_instance(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**GHE, **{"github.token": "public-secret"}))
    responses.get(f"{GHE_API}/tags", json=[])

    remotes.remote_for("corp", "o", "r").list_tags()

    assert "Authorization" not in responses.calls[0].request.headers


def test_instance_token_ignores_foreign_hosts() -> None:
    token = remotes.InstanceToken("secret", frozenset({"api.github.com"}))
    foreign = requests.Request("GET", "https://downloads.example.test/tool.zip").prepare()
    own = requests.Request("GET", "https://api.github.com/repos/o/r").prepare()

    assert "Authorization" not in token(foreign).headers
    assert token(own).headers["Authorization"] == "Bearer secret"


# --- tokens from the environment ------------------------------------------------


@pytest.mark.parametrize(
    ("env", "config", "expected"),
    [
        ({"GH_TOKEN": "gh"}, None, ("gh", "GH_TOKEN")),
        ({"GITHUB_TOKEN": "env"}, "file", ("env", "GITHUB_TOKEN")),
        ({"GH_TOKEN": "gh", "GITHUB_TOKEN": "env"}, "file", ("gh", "GH_TOKEN")),
        ({"GH_TOKEN": "", "GITHUB_TOKEN": "  \t"}, "file", ("file", "github.token")),
        ({"GH_TOKEN": "  gh \n"}, None, ("gh", "GH_TOKEN")),
        ({}, None, None),
    ],
)
def test_github_token_precedence(monkeypatch, env: dict[str, str], config, expected) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"github.token": config}))
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    assert remotes.token_for(remotes.providers()["github"]) == expected


@responses.activate
def test_environment_token_authenticates_github(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"github.token": "file"}))
    monkeypatch.setenv("GITHUB_TOKEN", "env-secret")
    responses.get("https://api.github.com/repos/o/r/tags", json=[])

    Github(owner="o", repo="r").list_tags()

    assert responses.calls[0].request.headers["Authorization"] == "Bearer env-secret"


@responses.activate
def test_gitlab_token_variable(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"gitlab.token": "file"}))
    monkeypatch.setenv("GITLAB_TOKEN", "glpat-env")
    monkeypatch.setenv("GH_TOKEN", "gh-secret")
    responses.get(f"{GL_API}/repository/tags?per_page=100", json=[])

    remotes.remote_for("gitlab", "gitlab-org", "cli").list_tags()  # type: ignore[attr-defined]

    assert responses.calls[0].request.headers["Authorization"] == "Bearer glpat-env"


@pytest.mark.parametrize(
    ("entry", "api"),
    [
        (GHE, f"{GHE_API}/tags"),
        (
            {"corp.url": "https://git.corp.test", "corp.provider": "gitlab"},
            "https://git.corp.test/api/v4/projects/o%2Fr/repository/tags?per_page=100",
        ),
    ],
)
@responses.activate
def test_token_variables_never_reach_custom_instances(monkeypatch, entry: dict[str, str], api: str) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**entry))
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GITLAB_TOKEN"):
        monkeypatch.setenv(name, "leak")
    responses.get(api, json=[])

    remotes.remote_for("corp", "o", "r").list_tags()  # type: ignore[attr-defined]

    assert "Authorization" not in responses.calls[0].request.headers
    assert remotes.token_for(remotes.providers()["corp"]) is None


def test_token_variables_never_supply_gitea_or_direct(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GITLAB_TOKEN"):
        monkeypatch.setenv(name, "leak")

    registry = remotes.providers()

    assert remotes.token_for(registry["gitea"]) is None
    assert remotes.token_for(registry["direct"]) is None


@responses.activate
def test_environment_token_is_not_sent_to_download_hosts(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    monkeypatch.setenv("GH_TOKEN", "env-secret")
    payload = _release_payload()
    payload["assets"] = [_asset_payload(1, "tool-x86_64-unknown-linux-gnu.tar.gz")]
    responses.get(LATEST_URL, json=payload)
    responses.get(
        f"{ASSET_API}/tool-x86_64-unknown-linux-gnu.tar.gz",
        status=302,
        headers={"Location": "https://objects.example.test/blob"},
    )
    responses.get("https://objects.example.test/blob", body=b"data")

    Github(owner="apple", repo="swift-protobuf").download_asset()

    api, asset, blob = (call.request for call in responses.calls)
    assert api.headers["Authorization"] == asset.headers["Authorization"] == "Bearer env-secret"
    assert "Authorization" not in blob.headers


@responses.activate
def test_token_source_is_logged_once_without_the_value(monkeypatch, caplog) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    monkeypatch.setenv("GH_TOKEN", "env-secret")
    responses.get("https://api.github.com/repos/o/r/tags", json=[])
    caplog.set_level(logging.DEBUG, logger="gitnest")

    Github(owner="o", repo="r").list_tags()
    Github(owner="o", repo="r").list_tags()

    sources = [record.getMessage() for record in caplog.records if "token from" in record.getMessage()]
    assert sources == ["Using github token from GH_TOKEN"]
    assert "env-secret" not in caplog.text


@responses.activate
def test_enterprise_download_uses_its_api_and_layout(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path, **GHE, **{"corp.token": "corp-secret"}))
    payload = _release_payload()
    payload["assets"] = [
        _asset_payload(1, "tool-x86_64-unknown-linux-gnu.tar.gz")
        | {
            "url": f"{GHE_API}/releases/assets/1",
            "browser_download_url": "https://ghe.example.test/o/r/releases/download/v1.0.0/tool-x86_64-unknown-linux-gnu.tar.gz",
        }
    ]
    responses.get(f"{GHE_API}/releases/tags/v1.0.0", json=payload)
    responses.get(f"{GHE_API}/releases/assets/1", body=b"private")

    result = Remote.parse_target("corp/o/r/v1.0.0").remote.download_asset("v1.0.0")  # type: ignore[attr-defined]

    assert result.path == tmp_path.joinpath("corp", "o", "r", "v1.0.0", "tool-x86_64-unknown-linux-gnu.tar.gz")
    assert result.path.read_bytes() == b"private"
    assert result.source_url.startswith("https://ghe.example.test/o/r/releases/download/")
    assert all(call.request.headers["Authorization"] == "Bearer corp-secret" for call in responses.calls)


@responses.activate
def test_private_source_archive_keeps_its_file_name(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path, **{"github.token": "secret"}))
    _archive_release()
    responses.get(
        "https://api.github.com/repos/apple/swift-protobuf/tarball/refs/tags/v1.0.0",
        body=b"tarball",
    )

    result = Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", ".tar.gz", source_archive=True)

    assert result.path == tmp_path.joinpath("github", "apple", "swift-protobuf", "v1.0.0", "v1.0.0.tar.gz")
    assert result.source_url == "https://github.com/apple/swift-protobuf/archive/refs/tags/v1.0.0.tar.gz"
    assert responses.calls[-1].request.headers["Authorization"] == "Bearer secret"


def _http_error(url: str, status: int, headers: dict[str, str] | None = None, history_url: str | None = None):
    response = requests.Response()
    response.status_code = status
    response.url = url
    response.headers.update(headers or {})
    if history_url is not None:
        first = requests.Response()
        first.url = history_url
        response.history = [first]
    return requests.HTTPError(f"{status} Client Error", response=response)


def test_explain_http_error_names_the_enterprise_instance(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**GHE))

    limit = remotes.explain_http_error(_http_error(f"{GHE_API}/releases", 429, {"X-RateLimit-Remaining": "0"}))
    token = remotes.explain_http_error(_http_error("https://api.github.com/repos/o/r", 401))
    missing = remotes.explain_http_error(_http_error("https://api.github.com/repos/o/r/releases/tags/1.2.0", 404))

    assert limit is not None and limit.startswith("corp API rate limit exceeded") and "corp.token" in limit
    assert token is not None and token.startswith("github rejected the configured token") and "github.token" in token
    assert missing is not None and "Not found on github: https://api.github.com/repos/o/r/releases/tags/1.2.0" in missing
    assert "tags match exactly" in missing


def test_error_hints_name_the_token_source(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**GHE, **{"github.token": "file"}))
    monkeypatch.setenv("GITHUB_TOKEN", "env-secret")
    exhausted = {"X-RateLimit-Remaining": "0"}

    rejected = remotes.explain_http_error(_http_error("https://api.github.com/repos/o/r", 401))
    limit = remotes.explain_http_error(_http_error("https://api.github.com/repos/o/r", 403, exhausted))
    corp = remotes.explain_http_error(_http_error(f"{GHE_API}/releases", 403, exhausted))

    assert rejected == (
        "github rejected the token from GITHUB_TOKEN (401 Client Error). Check or unset GITHUB_TOKEN."
    )
    assert limit == (
        "github API rate limit exceeded (403 Client Error). "
        "Set github.token with gitnest config, or GH_TOKEN, to raise the limit."
    )
    assert corp == "corp API rate limit exceeded (403 Client Error). Set corp.token with gitnest config to raise the limit."
    assert "env-secret" not in f"{rejected}{limit}{corp}"


def test_rejected_configured_token_keeps_the_config_hint(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"github.token": "file"}))

    rejected = remotes.explain_http_error(_http_error("https://api.github.com/repos/o/r", 401))

    assert rejected == (
        "github rejected the configured token (401 Client Error). Check github.token with gitnest config."
    )


def test_explain_http_error_uses_the_first_url_of_a_redirect(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    error = _http_error("https://objects.example.test/blob", 404, history_url=f"{ASSET_API}/1")

    assert remotes.explain_http_error(error) is not None
    assert remotes.explain_http_error(_http_error("https://objects.example.test/blob", 404)) is None


# --- nested owners --------------------------------------------------------------


def test_owner_directory_names_round_trip() -> None:
    assert remotes.owner_dir_name("acme") == "acme"
    assert remotes.owner_dir_name("gitlab-org/security-products/analyzers") == "gitlab-org~security-products~analyzers"
    assert remotes.owner_from_dir("gitlab-org~security-products~analyzers") == "gitlab-org/security-products/analyzers"


@pytest.mark.parametrize("owner", ["ac~me", "a//b", "a/../b", "/a", "a/"])
def test_owner_directory_names_reject_invalid_segments(owner: str) -> None:
    with pytest.raises(ValueError):
        remotes.owner_dir_name(owner)


def test_release_dir_keeps_nested_owners_at_one_level(tmp_path) -> None:
    path = remotes.release_dir(tmp_path, "direct", "acme/tools", "cli", "rel/1.0")

    assert path == tmp_path.joinpath("direct", "acme~tools", "cli", "rel-1.0")


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("github", "o", "r", None), "github/o/r"),
        (("github", "o", "r", "v1"), "github/o/r/v1"),
        (("gitlab", "a/b", "c", None), "gitlab/a/b/c/-"),
        (("direct", "acme/tools", "cli", "TAG"), "direct/acme/tools/cli/-/TAG"),
    ],
)
def test_format_target_writes_the_nested_form(args, expected: str) -> None:
    assert remotes.format_target(*args) == expected


def test_check_owner_accepts_nested_groups_by_provider_type(monkeypatch) -> None:
    monkeypatch.setattr(
        remotes,
        "CONF",
        _conf(**{"lab.url": "https://lab.test", "lab.provider": "gitlab", "tea.url": "https://tea.test", "tea.provider": "gitea"}),
    )
    registry = remotes.providers()

    for name in ("gitlab", "lab", "direct"):
        assert remotes.check_owner(registry[name], "a/b") == "a/b"
    for name in ("github", "gitea", "tea"):
        with pytest.raises(ValueError, match=f"Provider {name} does not support nested groups: a/b"):
            remotes.check_owner(registry[name], "a/b")
    with pytest.raises(ValueError, match="'ac~me'"):
        remotes.check_owner(registry["direct"], "ac~me")


@pytest.mark.parametrize(
    ("text", "owner", "repo", "tag", "ext", "pattern"),
    [
        ("gitlab/a/b/c/-", "a/b", "c", None, None, None),
        ("gitlab/a/b/c/-/v1.0", "a/b", "c", "v1.0", None, None),
        ("gitlab/a/b/c/-/cli/v1.0/.zip", "a/b", "c", "cli/v1.0", ".zip", None),
        ("gitlab/a/b/c/-/.tar.gz", "a/b", "c", None, ".tar.gz", None),
        ("gitlab/a/b/c/d/-/v1/*musl*", "a/b/c", "d", "v1", None, "*musl*"),
        ("direct/acme/tools/cli/-/1.0", "acme/tools", "cli", "1.0", None, None),
        ("github/o/r/-/v1.2.0", "o", "r", "v1.2.0", None, None),
        ("gitlab/a/b/c/v1", "a", "b", "c/v1", None, None),
    ],
)
def test_parse_nested_release_targets(monkeypatch, text, owner, repo, tag, ext, pattern) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    target = Remote.parse_target(text)

    assert target.remote._repo_path() == (owner, repo)
    assert (target.tag, target.ext, target.pattern, target.latest) == (tag, ext, pattern, tag is None)


@pytest.mark.parametrize("text", ["gitlab/c/-/v1", "gitlab/-/v1", "gitlab/a/b/-/v1/-/v2", "gitlab/a/b/-/-"])
def test_parse_target_rejects_misplaced_separators(monkeypatch, text: str) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    with pytest.raises(ValueError, match="PROVIDER/GROUP/.../REPO/-") as excinfo:
        Remote.parse_target(text)
    assert "PROVIDER/OWNER/REPO[/TAG][/SELECTOR]" in str(excinfo.value)


def test_parse_target_rejects_nested_github_owner_and_tilde(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    with pytest.raises(ValueError, match="github does not support nested groups"):
        Remote.parse_target("github/a/b/c/-/v1")
    with pytest.raises(ValueError, match="'ac~me'"):
        Remote.parse_target("direct/ac~me/tool/1.0")


def test_nested_direct_hint_uses_the_nested_form(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    target = Remote.parse_target("direct/acme/tools/cli/-/1.0")

    with pytest.raises(ValueError, match="--from direct/acme/tools/cli/-/TAG PATH"):
        remotes.require_release_support(target.remote, "Download")


# --- GitLab ---------------------------------------------------------------------

GL_WEB = "https://gitlab.com/gitlab-org/cli"
GL_API = "https://gitlab.com/api/v4/projects/gitlab-org%2Fcli"
GL_TAG = "v1.135.0"


def _gl_link(link_id: int, name: str, *, path: str | None = None, url: str | None = None, tag: str = GL_TAG) -> dict:
    target = url or f"https://gitlab.com/api/v4/projects/gitlab-org%2Fcli/packages/generic/glab/1.135.0/{name}"
    direct = f"{GL_WEB}/-/releases/{tag}/downloads/{path}" if path else target
    return {"id": link_id, "name": name, "url": target, "direct_asset_url": direct, "link_type": "other"}


def _gl_release(tag: str = GL_TAG, links: list[dict] | None = None, *, upcoming: bool = False) -> dict:
    return {
        "name": f"Release {tag}",
        "tag_name": tag,
        "created_at": "2026-12-03T04:30:49.347Z",
        "released_at": "2026-12-03T04:30:49.347Z",
        "upcoming_release": upcoming,
        "assets": {
            "count": 4,
            "sources": [
                {"format": fmt, "url": f"{GL_WEB}/-/archive/{tag}/cli-{tag}.{fmt}"} for fmt in ("zip", "tar.gz", "tar.bz2", "tar")
            ],
            "links": links if links is not None else [
                _gl_link(1, "glab_1.135.0_linux_amd64.tar.gz", path="glab_1.135.0_linux_amd64.tar.gz"),
                _gl_link(2, "glab_1.135.0_darwin_arm64.tar.gz", path="glab_1.135.0_darwin_arm64.tar.gz"),
                _gl_link(3, "glab_1.135.0_windows_amd64.zip", path="glab_1.135.0_windows_amd64.zip"),
                _gl_link(4, "checksums.txt", path="checksums.txt"),
            ],
        },
        "_links": {"self": f"{GL_WEB}/-/releases/{tag}"},
    }


@pytest.mark.parametrize(
    ("url", "owner", "repo", "expected"),
    [
        (GL_WEB, "gitlab-org", "cli", {"kind": "repo"}),
        (f"{GL_WEB}/-/releases", "gitlab-org", "cli", {"kind": "release", "latest": True}),
        (f"{GL_WEB}/-/releases/permalink/latest", "gitlab-org", "cli", {"kind": "release", "latest": True}),
        (f"{GL_WEB}/-/releases/{GL_TAG}", "gitlab-org", "cli", {"kind": "release", "tag": GL_TAG}),
        (f"{GL_WEB}/-/releases/cli%2Fv1", "gitlab-org", "cli", {"kind": "release", "tag": "cli/v1"}),
        (
            f"{GL_WEB}/-/releases/{GL_TAG}/downloads/bin/glab.tar.gz",
            "gitlab-org", "cli", {"kind": "asset", "tag": GL_TAG, "filename": "glab.tar.gz", "ext": ".tar.gz"},
        ),
        (
            f"{GL_WEB}/-/releases/permalink/latest/downloads/glab.zip",
            "gitlab-org", "cli", {"kind": "asset", "tag": None, "latest": True, "filename": "glab.zip"},
        ),
        (f"{GL_WEB}/-/tags/{GL_TAG}", "gitlab-org", "cli", {"kind": "tag", "tag": GL_TAG}),
        (f"{GL_WEB}/-/tree/cli/v1", "gitlab-org", "cli", {"kind": "tag", "tag": "cli/v1"}),
        (f"{GL_WEB}/-/archive/{GL_TAG}/cli-{GL_TAG}.tar.gz", "gitlab-org", "cli", {"kind": "archive", "tag": GL_TAG, "ext": ".tar.gz"}),
        (f"{GL_WEB}/-/commit/abc123", "gitlab-org", "cli", {"kind": "commit", "commit_id": "abc123"}),
        (
            "https://gitlab.com/gitlab-org/security-products/analyzers/semgrep/-/releases/v5.0.0",
            "gitlab-org/security-products/analyzers", "semgrep", {"kind": "release", "tag": "v5.0.0"},
        ),
        ("https://gitlab.com/a/b/c", "a/b", "c", {"kind": "repo"}),
        (f"{GL_WEB}/-/merge_requests/1", "gitlab-org", "cli", {"kind": "repo"}),
    ],
)
def test_gitlab_url_forms(monkeypatch, url: str, owner: str, repo: str, expected: dict) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    target = Remote.parse_url_target(url)

    assert isinstance(target.remote, remotes.Gitlab)
    assert target.remote._repo_path() == (owner, repo)
    for key, value in expected.items():
        assert getattr(target, key) == value, key


def test_gitlab_custom_instance_under_a_path_prefix(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"corp.url": "https://example.com/gitlab", "corp.provider": "gitlab"}))

    target = Remote.parse_url_target("https://example.com/gitlab/a/b/c/-/releases/v1")

    assert isinstance(target.remote, remotes.Gitlab)
    assert (target.remote.name, target.remote._repo_path(), target.tag) == ("corp", ("a/b", "c"), "v1")
    assert target.remote._project_api() == "https://example.com/gitlab/api/v4/projects/a%2Fb%2Fc"


def test_gitlab_release_links_become_assets_named_after_files() -> None:
    runner = _gl_link(
        10, "package: RPM x86_64", path="packages/rpm/gitlab-runner_x86_64.rpm",
        url="https://gitlab-runner-downloads.s3.amazonaws.com/v19.5.5/rpm/gitlab-runner_x86_64.rpm",
    )
    fdroid = {
        "id": 11, "name": "org.fdroid.fdroid_1023052.apk", "link_type": "package",
        "url": "https://gitlab.com/fdroid/fdroidclient/-/package_files/286373490/download",
        "direct_asset_url": "https://gitlab.com/fdroid/fdroidclient/-/package_files/286373490/download",
    }
    inkscape = {
        "id": 12, "name": "source tarball", "link_type": "other",
        "url": "https://inkscape.org/gallery/item/53679/inkscape-1.4.tar.xz",
        "direct_asset_url": "https://inkscape.org/gallery/item/53679/inkscape-1.4.tar.xz",
    }

    assets = [remotes.Gitlab._link_asset(link, "v1") for link in (runner, fdroid, inkscape)]

    assert [(a.name, a.label) for a in assets] == [
        ("gitlab-runner_x86_64.rpm", "package: RPM x86_64"),
        ("org.fdroid.fdroid_1023052.apk", None),
        ("inkscape-1.4.tar.xz", "source tarball"),
    ]
    assert assets[0].size is None
    assert assets[0].download_url == f"{GL_WEB}/-/releases/{GL_TAG}/downloads/packages/rpm/gitlab-runner_x86_64.rpm"
    assert assets[0].raw["direct_asset_path"] == "packages/rpm/gitlab-runner_x86_64.rpm"


@responses.activate
def test_gitlab_releases_map_and_classify(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(f"{GL_API}/releases", json=[_gl_release("v2.0.0", upcoming=True), _gl_release()])

    upcoming, stable = remotes.remote_for("gitlab", "gitlab-org", "cli").list_releases()  # type: ignore[attr-defined]

    assert (upcoming.classification, stable.classification) == ("upcoming", "stable")
    assert (stable.id, stable.tag_name, stable.url) == (None, GL_TAG, f"{GL_WEB}/-/releases/{GL_TAG}")
    assert stable.published_at == "2026-12-03T04:30:49.347Z"
    assert responses.calls[0].request.url == f"{GL_API}/releases?per_page=100"


@responses.activate
def test_gitlab_latest_download_goes_through_the_api_with_the_token(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path, **{"gitlab.token": "glpat"}))
    responses.get(f"{GL_API}/releases/permalink/latest", status=302, headers={"Location": f"{GL_API}/releases/{GL_TAG}"})
    responses.get(f"{GL_API}/releases/{GL_TAG}", json=_gl_release())
    responses.get(f"{GL_API}/releases/{GL_TAG}/downloads/glab_1.135.0_linux_amd64.tar.gz", body=b"glab")
    responses.get(f"{GL_API}/releases/{GL_TAG}/downloads/checksums.txt", body=f"{_sha(b'glab')}  glab_1.135.0_linux_amd64.tar.gz\n")

    result = Remote.parse_target("gitlab/gitlab-org/cli").remote.download_asset(prerelease=True)  # type: ignore[attr-defined]

    assert result.path == tmp_path.joinpath("gitlab", "gitlab-org", "cli", GL_TAG, "glab_1.135.0_linux_amd64.tar.gz")
    assert result.path.read_bytes() == b"glab"
    assert result.source_url == f"{GL_WEB}/-/releases/{GL_TAG}/downloads/glab_1.135.0_linux_amd64.tar.gz"
    assert all(call.request.headers["Authorization"] == "Bearer glpat" for call in responses.calls)
    assert result.verification == Verification("verified", "checksum-file", "checksums.txt", _sha(b"glab"))


@responses.activate
def test_gitlab_links_on_other_hosts_get_no_token(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path, **{"gitlab.token": "glpat"}))
    link = {
        "id": 5, "name": "Linux build", "link_type": "other",
        "url": "https://downloads.example.org/app-linux-x86_64.tar.gz",
        "direct_asset_url": "https://downloads.example.org/app-linux-x86_64.tar.gz",
    }
    responses.get(f"{GL_API}/releases/{GL_TAG}", json=_gl_release(links=[link]))
    responses.get("https://downloads.example.org/app-linux-x86_64.tar.gz", body=b"app")

    result = remotes.remote_for("gitlab", "gitlab-org", "cli").download_asset(GL_TAG)  # type: ignore[attr-defined]

    assert result.filename == "app-linux-x86_64.tar.gz"
    api, asset = (call.request for call in responses.calls)
    assert api.headers["Authorization"] == "Bearer glpat"
    assert "Authorization" not in asset.headers


@pytest.mark.parametrize(("ext", "source_archive"), [(".zip", False), (".tar", True), (".tar.bz2", True)])
@responses.activate
def test_gitlab_source_archives(monkeypatch, tmp_path, ext: str, source_archive: bool) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    linux_only = [_gl_link(1, "glab_1.135.0_linux_amd64.tar.gz", path="glab_1.135.0_linux_amd64.tar.gz")]
    responses.get(f"{GL_API}/releases/{GL_TAG}", json=_gl_release(links=linux_only))
    responses.get(f"{GL_API}/repository/archive{ext}?sha={GL_TAG}", body=b"src")

    gitlab = remotes.remote_for("gitlab", "gitlab-org", "cli")
    result = gitlab.download_asset(GL_TAG, ext, source_archive=source_archive)  # type: ignore[attr-defined]

    assert result.source == "archive"
    assert result.path == tmp_path.joinpath("gitlab", "gitlab-org", "cli", GL_TAG, f"cli-{GL_TAG}{ext}")
    assert result.source_url == f"{GL_WEB}/-/archive/{GL_TAG}/cli-{GL_TAG}{ext}"


@responses.activate
def test_gitlab_nested_project_layout_and_api_path(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    api = "https://gitlab.com/api/v4/projects/a%2Fb%2Fc"
    release = _gl_release(links=[])
    release["assets"]["sources"] = []
    responses.get(f"{api}/releases/v1", json=release | {"tag_name": "v1"})
    responses.get(f"{api}/repository/archive.zip?sha=v1", body=b"src")

    result = Remote.parse_target("gitlab/a/b/c/-/v1/.zip").remote.download_asset("v1", ".zip")  # type: ignore[attr-defined]

    assert result.path == tmp_path.joinpath("gitlab", "a~b", "c", "v1", "c-v1.zip")
    assert result.source_url == "https://gitlab.com/a/b/c/-/archive/v1/c-v1.zip"


@responses.activate
def test_gitlab_pattern_and_dry_run_use_file_names_and_show_labels(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    links = [
        _gl_link(1, "package: RPM x86_64", path="packages/rpm/gitlab-runner_x86_64.rpm"),
        _gl_link(2, "package: RPM aarch64", path="packages/rpm/gitlab-runner_aarch64.rpm"),
        _gl_link(3, "binary: Linux amd64", path="binaries/gitlab-runner-linux-amd64.tar.gz"),
    ]
    responses.get(f"{GL_API}/releases/{GL_TAG}", json=_gl_release(links=links))

    gitlab = remotes.remote_for("gitlab", "gitlab-org", "cli")
    report = gitlab.resolve_asset(GL_TAG, pattern="*x86_64.rpm", install_packages=False).report()  # type: ignore[attr-defined]

    labels = {item["name"]: item["label"] for item in report["assets"]}
    assert labels["gitlab-runner_x86_64.rpm"] == "package: RPM x86_64"
    assert labels["gitlab-runner-linux-amd64.tar.gz"] == "binary: Linux amd64"
    statuses = {item["name"]: item["status"] for item in report["assets"]}
    assert statuses["gitlab-runner-linux-amd64.tar.gz"] == "excluded"


@responses.activate
def test_gitlab_tags_and_commits(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    tag = {"name": GL_TAG, "target": "t", "commit": {"id": "abc", "web_url": f"{GL_WEB}/-/commit/abc"}}
    responses.get(f"{GL_API}/repository/tags?per_page=100", json=[tag])
    responses.get(f"{GL_API}/repository/tags/cli%2Fv1", json=tag | {"name": "cli/v1"})
    responses.get(
        f"{GL_API}/repository/commits/abc",
        json={"id": "abc", "message": "Fix", "authored_date": "2026-12-01T00:00:00Z"},
    )
    gitlab = remotes.remote_for("gitlab", "gitlab-org", "cli")

    assert gitlab.get_latest_tag().sha == "abc"
    assert gitlab.get_tag("cli/v1").name == "cli/v1"
    [commit] = Remote.track_commit_url(f"{GL_WEB}/-/commit/abc")
    assert (commit.sha, commit.message, commit.date) == ("abc", "Fix", "2026-12-01T00:00:00Z")


@responses.activate
def test_gitlab_project_without_releases(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(f"{GL_API}/releases?per_page=100", json=[])

    with pytest.raises(ValueError, match="no published releases") as excinfo:
        remotes.remote_for("gitlab", "gitlab-org", "cli").resolve_asset()  # type: ignore[attr-defined]
    assert "gitlab/gitlab-org/cli/TAG" in str(excinfo.value)


def test_gitlab_error_explanations(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())

    missing = remotes.explain_http_error(_http_error(f"{GL_API}/releases/v9", 404))
    limited = remotes.explain_http_error(_http_error(f"{GL_API}/releases", 429, {"RateLimit-Remaining": "0"}))
    rejected = remotes.explain_http_error(_http_error(f"{GL_API}/releases", 401))

    assert missing is not None and missing.startswith(f"Not found on gitlab: {GL_API}/releases/v9")
    assert "Private projects need gitlab.token or GITLAB_TOKEN." in missing
    assert limited is not None and "gitlab API rate limit exceeded" in limited
    assert "Set gitlab.token with gitnest config, or GITLAB_TOKEN, to raise the limit." in limited
    assert rejected is not None and "Check gitlab.token" in rejected


def test_gitlab_rejected_environment_token(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    monkeypatch.setenv("GITLAB_TOKEN", "glpat-env")

    rejected = remotes.explain_http_error(_http_error(f"{GL_API}/releases", 401))

    assert rejected == "gitlab rejected the token from GITLAB_TOKEN (401 Client Error). Check or unset GITLAB_TOKEN."


def test_custom_gitlab_hints_name_no_variables(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(**{"corp.url": "https://git.corp.test", "corp.provider": "gitlab"}))
    api = "https://git.corp.test/api/v4/projects/o%2Fr/releases"

    missing = remotes.explain_http_error(_http_error(f"{api}/v9", 404))
    limited = remotes.explain_http_error(_http_error(api, 429))

    assert missing is not None and missing.endswith("Private projects need corp.token.")
    assert limited is not None and limited.endswith("Set corp.token with gitnest config to raise the limit.")


# --- release channels -----------------------------------------------------------


@pytest.mark.parametrize(
    "tag",
    ["v2.0.0-rc1", "1.2.0rc1", "1.2.0b2", "1.0a1", "1.2.0.dev3", "v1.0.0-beta.2", "v1.0.0-nightly.20261201",
     "1.0.0-alpha+001", "2.0-preview3", "v1.0.0-SNAPSHOT"],
)
def test_prerelease_tags(tag: str) -> None:
    assert remotes.is_prerelease_tag(tag)


@pytest.mark.parametrize(
    "tag", ["v1.135.0", "v19.5.5", "INKSCAPE_1_4", "1.23.2", "v1.0.0+build.rc", "release-candidate", "hatchling-v1.33.0"]
)
def test_stable_tags(tag: str) -> None:
    assert not remotes.is_prerelease_tag(tag)


def test_selection_inputs_round_trip_channel() -> None:
    inputs = SelectionInputs(os="linux", channel="prerelease")

    assert SelectionInputs.from_record(inputs.as_record()) == inputs
    assert SelectionInputs.from_record({"os": "linux"}).channel is None  # type: ignore[union-attr]


def _gh_release(tag: str, *, prerelease: bool = False, draft: bool = False) -> dict:
    payload = _release_payload(prerelease=prerelease, draft=draft)
    payload["tag_name"] = tag
    payload["assets"] = [_asset_payload(1, "tool-x86_64-unknown-linux-gnu.tar.gz")]
    return payload


GH_RELEASES = "https://api.github.com/repos/apple/swift-protobuf/releases"


@responses.activate
def test_github_channels(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(LATEST_URL, json=_gh_release("v1.9.0"))
    responses.get(GH_RELEASES, json=[_gh_release("v2.1.0", draft=True), _gh_release("v2.0.0-rc1", prerelease=True)])
    github = Github(owner="apple", repo="swift-protobuf")

    stable = github.resolve_asset()
    pre = github.resolve_asset(prerelease=True)

    assert (stable.release.tag_name, stable.inputs.channel, stable.report()["channel"]) == ("v1.9.0", "stable", "stable")
    assert (pre.release.tag_name, pre.inputs.channel) == ("v2.0.0-rc1", "prerelease")


@responses.activate
def test_explicit_tags_ignore_the_channel(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(f"{GH_RELEASES}/tags/v2.0.0-rc1", json=_gh_release("v2.0.0-rc1", prerelease=True))

    resolution = Github(owner="apple", repo="swift-protobuf").resolve_asset("v2.0.0-rc1")

    assert resolution.release.tag_name == "v2.0.0-rc1"


@responses.activate
def test_github_only_prereleases(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(LATEST_URL, json={"message": "Not Found"}, status=404)
    responses.get(GH_RELEASES, json=[_gh_release("v2.0.0-rc1", prerelease=True)])

    with pytest.raises(ValueError, match="has only pre-releases. Pass --pre") as excinfo:
        Github(owner="apple", repo="swift-protobuf").resolve_asset()
    assert "github/apple/swift-protobuf/TAG" in str(excinfo.value)


@responses.activate
def test_github_prerelease_channel_without_releases(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(GH_RELEASES, json=[_gh_release("v3", draft=True)])

    with pytest.raises(ValueError, match="has no published releases"):
        Github(owner="apple", repo="swift-protobuf").resolve_asset(prerelease=True)


@responses.activate
def test_gitlab_channels_and_classification(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    releases = [_gl_release("v3.0.0", upcoming=True), _gl_release("v2.0.0-rc1"), _gl_release(GL_TAG)]
    responses.get(f"{GL_API}/releases?per_page=100", json=releases)
    responses.get(f"{GL_API}/releases/permalink/latest", json=_gl_release("v2.0.0-rc1"))
    gitlab = remotes.remote_for("gitlab", "gitlab-org", "cli")

    assert [release.classification for release in gitlab.list_releases()] == ["upcoming", "prerelease", "stable"]
    assert gitlab.get_latest_release().tag_name == GL_TAG
    assert gitlab.get_latest_release(prerelease=True).tag_name == "v2.0.0-rc1"


@responses.activate
def test_gitlab_only_prereleases(monkeypatch) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf())
    responses.get(f"{GL_API}/releases?per_page=100", json=[_gl_release("v2.0.0-rc1")])

    with pytest.raises(ValueError, match="only pre-releases. Pass --pre") as excinfo:
        remotes.remote_for("gitlab", "gitlab-org", "cli").resolve_asset()  # type: ignore[attr-defined]
    assert "gitlab/gitlab-org/cli/TAG" in str(excinfo.value)


# --- SHA-256 verification ------------------------------------------------------------

TOOL = "tool.tar.gz"
DATA = b"tool-bytes"
TAG_URL = "https://api.github.com/repos/apple/swift-protobuf/releases/tags/v1.0.0"


def _digest_release(*names: str, digest: str | None = None, data: bytes = DATA) -> None:
    """Serve release v1.0.0 with TOOL (optionally with a forge digest) and the named checksum files."""
    payload = _release_payload()
    tool = _asset_payload(1, TOOL, size=len(data))
    if digest is not None:
        tool["digest"] = digest
    payload["assets"] = [tool, *(_asset_payload(index + 2, name) for index, name in enumerate(names))]
    responses.get(TAG_URL, json=payload)


def _tool_dir(tmp_path):
    return tmp_path / "github" / "apple" / "swift-protobuf" / "v1.0.0"


def _download(**kwargs):
    return Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", filename=TOOL, **kwargs)


def _urls() -> list[str]:
    return [str(call.request.url) for call in responses.calls]


def test_github_reads_sha256_forge_digests_only() -> None:
    def info(value):
        return Github._asset_info({**_asset_payload(1, TOOL), "digest": value}).digest

    assert info(f"sha256:{_sha(DATA).upper()}") == _sha(DATA)
    assert info(f"sha512:{'a' * 128}") is None
    assert info(None) is None
    assert info("sha256:short") is None


@responses.activate
def test_forge_digest_verifies_without_reading_checksum_files(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release("checksums.txt", digest=f"sha256:{_sha(DATA)}")
    responses.get(f"{ASSET_API}/{TOOL}", body=DATA)

    result = _download()

    assert result.verification == Verification("verified", "forge", None, _sha(DATA))
    assert _urls() == [TAG_URL, f"{ASSET_API}/{TOOL}"]


@responses.activate
def test_per_asset_hash_only_file_supplies_the_digest(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release(f"{TOOL}.sha256", "checksums.txt")
    responses.get(f"{ASSET_API}/{TOOL}.sha256", body=f"{_sha(DATA)}\n")
    responses.get(f"{ASSET_API}/{TOOL}", body=DATA)

    result = _download()

    assert result.verification == Verification("verified", "checksum-file", f"{TOOL}.sha256", _sha(DATA))
    assert f"{ASSET_API}/checksums.txt" not in _urls()


@responses.activate
def test_release_wide_files_are_the_fallback_when_per_asset_files_list_other_names(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release(f"{TOOL}.sha256sum", "tool_1.0_checksums.txt", "SHA256SUMS.asc")
    responses.get(f"{ASSET_API}/{TOOL}.sha256sum", body=f"{_sha(b'x')}  other.tar.gz\n")
    responses.get(f"{ASSET_API}/tool_1.0_checksums.txt", body=f"{_sha(DATA)}  ./{TOOL}\n")
    responses.get(f"{ASSET_API}/{TOOL}", body=DATA)

    result = _download()

    assert result.verification == Verification("verified", "checksum-file", "tool_1.0_checksums.txt", _sha(DATA))
    assert f"{ASSET_API}/SHA256SUMS.asc" not in _urls()


@responses.activate
def test_disagreeing_release_wide_files_fail_before_the_download(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release("SHA256SUMS", "checksums.txt")
    responses.get(f"{ASSET_API}/SHA256SUMS", body=f"{_sha(DATA)}  {TOOL}\n")
    responses.get(f"{ASSET_API}/checksums.txt", body=f"{_sha(b'other')}  {TOOL}\n")

    with pytest.raises(DigestConflictError, match=r"SHA256SUMS: .*checksums.txt: .*--sha256"):
        _download()
    assert f"{ASSET_API}/{TOOL}" not in _urls()
    assert not tmp_path.joinpath("github").exists()


@responses.activate
def test_disagreeing_per_asset_files_fail_without_reading_release_wide_files(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release(f"{TOOL}.sha256", f"{TOOL}.sha256sum", "checksums.txt")
    responses.get(f"{ASSET_API}/{TOOL}.sha256", body=f"{_sha(DATA)}\n")
    responses.get(f"{ASSET_API}/{TOOL}.sha256sum", body=f"{_sha(b'other')}  {TOOL}\n")

    with pytest.raises(DigestConflictError) as exc:
        _download()
    assert f"{TOOL}.sha256: {_sha(DATA)}" in str(exc.value)
    assert f"{TOOL}.sha256sum: {_sha(b'other')}" in str(exc.value)
    assert _urls() == [TAG_URL, f"{ASSET_API}/{TOOL}.sha256", f"{ASSET_API}/{TOOL}.sha256sum"]


@responses.activate
def test_user_digest_wins_over_a_different_forge_digest_with_a_warning(monkeypatch, tmp_path, caplog) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release(digest=f"sha256:{_sha(b'forge')}")
    responses.get(f"{ASSET_API}/{TOOL}", body=DATA)

    result = _download(sha256=f"sha256:{_sha(DATA).upper()}")

    assert result.verification == Verification("verified", "user", None, _sha(DATA))
    assert any("forge publishes another digest" in record.getMessage() for record in caplog.records)


@responses.activate
def test_malformed_user_digest_fails_before_any_request(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))

    with pytest.raises(ValueError, match="64 hexadecimal characters"):
        _download(sha256="1234")
    assert len(responses.calls) == 0


@responses.activate
def test_checksum_files_carry_the_token_only_on_instance_hosts(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path, **{"github.token": "secret"}))
    _digest_release("checksums.txt")
    responses.get(f"{ASSET_API}/checksums.txt", status=302, headers={"Location": "https://objects.example.test/sums"})
    responses.get("https://objects.example.test/sums", body=f"{_sha(DATA)}  {TOOL}\n")
    responses.get(f"{ASSET_API}/{TOOL}", body=DATA)

    assert _download().verification.verified

    _release, api_sums, blob_sums, _asset = (call.request for call in responses.calls)
    assert api_sums.headers["Authorization"] == "Bearer secret"
    assert api_sums.headers["Accept"] == "application/octet-stream"
    assert "Authorization" not in blob_sums.headers


@responses.activate
def test_source_archives_ignore_checksum_files(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    payload = _release_payload()
    payload["assets"] = [_asset_payload(2, "checksums.txt")]
    responses.get(TAG_URL, json=payload)
    responses.get(ZIPBALL_URL, body=b"archive")

    result = Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", ".zip", source_archive=True)

    assert result.verification == Verification("unverified", sha256=_sha(b"archive"))
    assert _urls() == [TAG_URL, ZIPBALL_URL]


@responses.activate
def test_source_archive_with_required_verification_needs_sha256(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _archive_release()

    with pytest.raises(DigestRequiredError, match="source archives have no published digest"):
        Github(owner="apple", repo="swift-protobuf").download_asset("v1.0.0", ".zip", require_digest=True)
    assert ZIPBALL_URL not in _urls()


@responses.activate
def test_too_many_checksum_files_fail_before_reading_the_next_group(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    wide = [f"part{index}_checksums.txt" for index in range(7)]
    _digest_release(f"{TOOL}.sha256", f"{TOOL}.sha256sum", *wide)
    responses.get(f"{ASSET_API}/{TOOL}.sha256", body="no entries\n")
    responses.get(f"{ASSET_API}/{TOOL}.sha256sum", body="no entries\n")

    with pytest.raises(ChecksumFileError, match=r"would read 9 checksum files .* more than the 8"):
        _download()
    assert _urls() == [TAG_URL, f"{ASSET_API}/{TOOL}.sha256", f"{ASSET_API}/{TOOL}.sha256sum"]


@responses.activate
def test_oversized_checksum_file_stops_reading_without_content_length(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release("checksums.txt")
    responses.get(f"{ASSET_API}/checksums.txt", body=b"")
    served: list[int] = []
    original = requests.Response.iter_content

    def endless(self, chunk_size=1, decode_unicode=False):
        if not str(self.url).endswith("/checksums.txt"):
            yield from original(self, chunk_size, decode_unicode)
            return
        while sum(served) < 4 * remotes.CHECKSUM_FILE_MAX_BYTES:  # bounded, in case the limit is broken
            served.append(chunk_size)
            yield b"x" * chunk_size

    monkeypatch.setattr(requests.Response, "iter_content", endless)

    with pytest.raises(ChecksumFileError, match="larger than 1 MiB"):
        _download()
    assert sum(served) == remotes.CHECKSUM_FILE_MAX_BYTES + remotes.CHECKSUM_READ_CHUNK
    assert f"{ASSET_API}/{TOOL}" not in _urls()


@responses.activate
def test_unavailable_checksum_file_fails_even_without_required_verification(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release("checksums.txt")
    responses.get(f"{ASSET_API}/checksums.txt", status=503)

    with pytest.raises(requests.HTTPError) as exc:
        _download()
    assert any("checksums.txt" in note and "--sha256" in note for note in exc.value.__notes__)
    assert f"{ASSET_API}/{TOOL}" not in _urls()


@responses.activate
def test_checksum_timeout_fails_naming_the_file(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release("checksums.txt")
    responses.get(f"{ASSET_API}/checksums.txt", body=requests.Timeout("read timed out"))

    with pytest.raises(requests.Timeout) as exc:
        _download()
    assert any("checksums.txt" in note for note in exc.value.__notes__)


@responses.activate
def test_checksum_file_that_is_not_utf8_fails(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release("checksums.txt")
    responses.get(f"{ASSET_API}/checksums.txt", body=b"\xff\xfe\x00bad")

    with pytest.raises(ChecksumFileError, match="checksums.txt is not UTF-8"):
        _download()


@responses.activate
def test_required_digest_without_source_makes_no_payload_request(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path, REQUIRE_DIGEST=True))
    _digest_release()

    with pytest.raises(DigestRequiredError, match=f"No SHA-256 digest is available for {TOOL}.*--sha256"):
        _download()
    assert _urls() == [TAG_URL]


@responses.activate
def test_fresh_mismatch_leaves_no_file_and_no_partial(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release(digest=f"sha256:{_sha(b'expected')}")
    responses.get(f"{ASSET_API}/{TOOL}", body=DATA)

    with pytest.raises(DigestMismatchError) as exc:
        _download()
    assert f"expected {_sha(b'expected')} (forge), got {_sha(DATA)}" in str(exc.value)
    assert list(_tool_dir(tmp_path).iterdir()) == []


@responses.activate
def test_unused_cached_file_that_fails_is_removed_and_downloaded_again(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release(digest=f"sha256:{_sha(DATA)}")
    responses.get(f"{ASSET_API}/{TOOL}", body=DATA)
    cached = _tool_dir(tmp_path) / TOOL
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"x" * len(DATA))  # right size, wrong bytes

    with pytest.raises(DigestMismatchError) as exc:
        _download(reuse=True)
    assert not cached.exists()
    assert any("Removed the cached download" in note for note in exc.value.__notes__)

    result = _download(reuse=True)
    assert (result.reused, cached.read_bytes()) == (False, DATA)


@responses.activate
def test_reused_file_of_an_installed_version_is_kept_on_mismatch(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release()
    cached = _tool_dir(tmp_path) / TOOL
    cached.parent.mkdir(parents=True)
    cached.write_bytes(DATA)
    (tmp_path / "installs.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "repos": {
                    "github/apple/swift-protobuf": {
                        "provider": "github", "owner": "apple", "repo": "swift-protobuf",
                        "installs": [{"id": "v1.0.0:x", "status": "installed", "tag": "v1.0.0", "destination": str(cached.parent)}],
                    }
                },
            }
        )
    )

    with pytest.raises(DigestMismatchError) as exc:
        _download(reuse=True, sha256=_sha(b"wrong"))
    assert cached.read_bytes() == DATA
    assert any("part of the installed version github/apple/swift-protobuf v1.0.0" in note for note in exc.value.__notes__)


@responses.activate
def test_competing_download_keeps_the_winner_and_removes_only_its_own_partial(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release()
    responses.get(f"{ASSET_API}/{TOOL}", body=DATA)
    winner = _tool_dir(tmp_path) / TOOL
    other_partial = winner.with_name(f"{TOOL}.other.part")
    original = requests.Response.iter_content

    def racing(self, chunk_size=1, decode_unicode=False):
        yield from original(self, chunk_size, decode_unicode)
        if not str(self.url).endswith(f"/{TOOL}"):
            return
        winner.write_bytes(b"winner")  # another gitnest finished first
        other_partial.write_bytes(b"in progress")

    monkeypatch.setattr(requests.Response, "iter_content", racing)

    with pytest.raises(FileExistsError, match="Another download saved"):
        _download()
    assert winner.read_bytes() == b"winner"
    assert sorted(path.name for path in winner.parent.iterdir()) == [TOOL, f"{TOOL}.other.part"]


@responses.activate
def test_gitlab_reuse_is_verified_with_a_checksum_file(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    responses.get(f"{GL_API}/releases/{GL_TAG}", json=_gl_release())
    responses.get(f"{GL_API}/releases/{GL_TAG}/downloads/checksums.txt", body=f"{_sha(b'glab')}  glab_1.135.0_linux_amd64.tar.gz\n")
    responses.get(f"{GL_API}/releases/{GL_TAG}/downloads/glab_1.135.0_linux_amd64.tar.gz", body=b"glab")
    cached = tmp_path.joinpath("gitlab", "gitlab-org", "cli", GL_TAG, "glab_1.135.0_linux_amd64.tar.gz")
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"truncated")  # GitLab reports no size, so only the digest catches it
    remote = remotes.remote_for("gitlab", "gitlab-org", "cli")

    with pytest.raises(DigestMismatchError, match="checksum-file checksums.txt"):
        remote.download_asset(GL_TAG, reuse=True)  # type: ignore[attr-defined]
    assert not cached.exists()

    result = remote.download_asset(GL_TAG, reuse=True)  # type: ignore[attr-defined]
    assert result.verification == Verification("verified", "checksum-file", "checksums.txt", _sha(b"glab"))


@responses.activate
def test_digest_plan_reads_checksums_only_and_writes_nothing(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release("SHA256SUMS")
    responses.get(f"{ASSET_API}/SHA256SUMS", body=f"{_sha(DATA)}  {TOOL}\n")
    remote = Github(owner="apple", repo="swift-protobuf")

    planned = remote.plan_digest(remote.resolve_asset("v1.0.0", filename=TOOL), require_digest=True)

    assert planned.report()["digest"] == {
        "source": "checksum-file", "checksum_file": "SHA256SUMS", "expected": _sha(DATA), "required": True, "blocked": False,
    }
    assert f"{ASSET_API}/{TOOL}" not in _urls()
    assert list(tmp_path.iterdir()) == []


@responses.activate
def test_digest_plan_reports_a_block_and_skips_ties(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(remotes, "CONF", _conf(APP_DIR=tmp_path))
    _digest_release()
    remote = Github(owner="apple", repo="swift-protobuf")
    resolution = remote.resolve_asset("v1.0.0", filename=TOOL)

    assert remote.plan_digest(resolution, require_digest=True).report()["digest"]["blocked"] is True
    assert remote.plan_digest(resolution, require_digest=False).report()["digest"] == {
        "source": None, "checksum_file": None, "expected": None, "required": False, "blocked": False,
    }
    tie = remotes.AssetResolution(release=resolution.release, inputs=resolution.inputs, selection=None)
    assert remote.plan_digest(tie).digest is None
