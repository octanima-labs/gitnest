from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import zipfile
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
import responses
import yaml

from gitnest import YAML_SCHEMA, platforms
from gitnest import __main__ as cli
from gitnest.digests import (
    DigestConflictError,
    DigestMismatchError,
    DigestRequiredError,
    ExpectedDigest,
    Verification,
)
from gitnest.platforms import Platform, SelectionInputs, select_assets
from gitnest.remotes import (
    AssetInfo,
    AssetResolution,
    CommitInfo,
    DownloadInfo,
    Github,
    ReleaseInfo,
    TagInfo,
)
from gitnest.utils import (
    AppListInfo,
    DownloadInstallInfo,
    EnsurePathInfo,
    HandoffInfo,
    InstallInfo,
    ListItemInfo,
    OwnerListInfo,
    ProviderListInfo,
    RemovedVersionInfo,
    RepoListInfo,
    SwitchInfo,
    TagListInfo,
    UninstallInfo,
    UpdateInfo,
)

# Level prefixes of status messages on stderr (tuning's default symbols).
INFO = "[*]"
SUCCESS = "[+]"
WARNING = "[-]"
ERROR = "[!]"


class _Conf:
    """Configuration stand-in; ``entries`` adds keys such as custom provider ``corp.url``."""

    def __init__(self, entries: dict[str, object] | None = None) -> None:
        self._values: dict[str, object] = {"APP_DIR": "~/Apps", **(entries or {})}
        self._entries = tuple(SimpleNamespace(key=key) for key in self._values)

    def get(self, key: str) -> object:
        return self._values.get(key)


@pytest.fixture(autouse=True)
def _linux_host(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(platforms, "detect_platform", lambda: Platform("linux", "x86_64", "gnu"))
    # Launchers and shortcuts go under tmp_path, never the real ~/.local.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_BIN_HOME", str(tmp_path / "bin"))
    monkeypatch.setattr("gitnest.remotes.host_package_kinds", lambda: frozenset())
    # Provider names come from the configuration; keep the real user configuration out of tests.
    monkeypatch.setattr("gitnest.remotes.CONF", _Conf())


def test_repository_url_reports_commit_url_guidance_without_traceback(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    url = "https://github.com/octanima-labs/edital"

    result = subprocess.run(
        [sys.executable, "-m", "gitnest", "track", url],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.startswith(f"{ERROR} Invalid commit URL: {url}")
    assert "/commit/SHA" in result.stderr
    assert "Traceback" not in result.stderr
    assert "ValueError" not in result.stderr


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ValueError("Invalid metadata; check APP_DIR/installs.yaml"), "Invalid metadata"),
        (FileNotFoundError("Asset does not exist: tool.zip"), "Asset does not exist"),
        (PermissionError("Cannot write to destination"), "Cannot write"),
        (requests.HTTPError("404 Not Found"), "404 Not Found"),
        (requests.Timeout("Request timed out"), "Request timed out"),
        (yaml.YAMLError("Invalid YAML"), "Invalid YAML"),
        (NotImplementedError("Provider is not supported"), "Provider is not supported"),
        (RuntimeError("An interactive terminal is required"), "interactive terminal"),
        (KeyError("unexpected_field"), "unexpected_field"),
        (Exception(), "Exception"),
    ],
)
def test_command_failures_use_stderr_and_nonzero_exit(monkeypatch, capsys, error, message) -> None:
    def fail(args):
        raise error

    monkeypatch.setattr(cli, "_list_apps", fail)

    with pytest.raises(SystemExit) as exc:
        cli.main(["list", "--yaml"])

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"{ERROR} ")
    assert message in captured.err
    assert "Traceback" not in captured.err


def _http_error(status: int, headers: dict[str, str] | None = None) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    response.url = "https://api.github.com/repos/frida/frida/releases/tags/nope"
    response.headers.update(headers or {})
    return requests.HTTPError(f"{status} Client Error", response=response)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            _http_error(404),
            (
                "Not found on github: https://api.github.com/repos/frida/frida/releases/tags/nope. Check the owner, "
                "repository, tag, or commit; tags match exactly"
            ),
        ),
        (
            _http_error(403, {"X-RateLimit-Remaining": "0"}),
            "github API rate limit exceeded (403 Client Error). Set github.token with gitnest config",
        ),
        (_http_error(401), "github rejected the configured token (401 Client Error). Check github.token"),
        (_http_error(403), f"{ERROR} 403 Client Error\n"),
    ],
)
def test_github_http_errors_explain_the_likely_cause(monkeypatch, capsys, error, expected) -> None:
    def fail(args):
        raise error

    monkeypatch.setattr(cli, "_list_apps", fail)

    with pytest.raises(SystemExit):
        cli.main(["list"])

    assert expected in capsys.readouterr().err


def test_command_failure_preserves_recovery_notes(monkeypatch, capsys) -> None:
    def fail(args):
        error = OSError("Could not save configuration")
        error.add_note("Accepted text retained at /recovery/conf.yaml")
        raise error

    monkeypatch.setattr(cli, "_config", fail)

    with pytest.raises(SystemExit) as exc:
        cli.main(["config"])

    assert exc.value.code == 1
    assert "/recovery/conf.yaml" in capsys.readouterr().err


def test_keyboard_interrupt_exits_without_traceback(monkeypatch, capsys) -> None:
    def interrupt(args):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_list_apps", interrupt)

    with pytest.raises(SystemExit) as exc:
        cli.main(["list"])

    assert exc.value.code == 130
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{ERROR} Interrupted\n"


def _release() -> ReleaseInfo:
    asset = AssetInfo(
        id=7,
        name="tool.tar.gz",
        size=12,
        download_url="https://example.test/tool.tar.gz",
        content_type="application/gzip",
        created_at=None,
        updated_at=None,
        raw={"ignored": True},
    )
    return ReleaseInfo(
        id=42,
        tag_name="v1.0.0",
        name="Version 1",
        url="https://example.test/release",
        created_at="2026-07-03T00:00:00Z",
        published_at="2026-07-04T00:00:00Z",
        classification="stable",
        assets=(asset,),
        raw={"ignored": True},
    )


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ([], "Use gitnest COMMAND --help"),
        (["track"], "overwriting PATH"),
        (["tag"], "Place --yaml before"),
        (["tag", "list"], "commit IDs"),
        (["tag", "latest"], "not a semantic-version maximum"),
        (["tag", "get"], "github/astral-sh/uv/0.5.0"),
        (["release"], "Place --yaml before"),
        (["release", "list"], "classification"),
        (["release", "latest"], "not the latest repository tag"),
        (["release", "get"], "github/astral-sh/uv/0.5.0"),
        (["download"], "Release asset URLs download that exact file"),
        (["install"], "the old version stays installed, inactive, for rollback"),
        (["uninstall"], "whole repo/tag directory"),
        (["switch"], "roll back to v9.0.0"),
        (["list"], "including missing destinations"),
        (["ensurepath"], "Open a new shell"),
        (["config"], "not configuration values"),
    ],
)
@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_help_exits_successfully(command, expected, flag, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main([*command, flag])

    assert exc.value.code == 0
    captured = capsys.readouterr()
    assert expected in " ".join(captured.out.split())
    assert captured.err == ""


def test_all_parser_arguments_have_help() -> None:
    from argparse import _SubParsersAction

    pending = [cli._parser()]
    while pending:
        parser = pending.pop()
        assert parser.description
        for action in parser._actions:
            if isinstance(action, _SubParsersAction):
                pending.extend(action.choices.values())
            else:
                assert action.help, (parser.prog, action.dest)


def test_track_with_owner_repo_prints_human_and_writes_csv(monkeypatch, capsys, tmp_path) -> None:
    def track_commit(self: Github, *commit_ids: str) -> list[CommitInfo]:
        assert commit_ids == ("abc123",)
        return [CommitInfo("abc123", "Add feature", "2026-07-04T00:00:00Z")]

    output = tmp_path / "commits.csv"
    monkeypatch.setattr(Github, "track_commit", track_commit)

    cli.main(["track", "--repo", "github/apple/swift-protobuf", "--output", str(output), "abc123"])

    assert capsys.readouterr().out.endswith("(abc123) Add feature (2026-07-04T00:00:00Z)\n")
    assert output.read_text() == "sha,message,date\nabc123,Add feature,2026-07-04T00:00:00Z\n"


def test_track_accepts_commit_urls(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        cli.Remote,
        "track_commit_url",
        staticmethod(lambda url: [CommitInfo("abc123", f"Tracked {url}", "2026-07-04T00:00:00Z")]),
    )

    cli.main(["track", "https://github.com/apple/swift-protobuf/commit/abc123"])

    assert "Tracked https://github.com/apple/swift-protobuf/commit/abc123" in capsys.readouterr().out


def test_enterprise_http_errors_name_the_instance(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "gitnest.remotes.CONF", _Conf(entries={"corp.url": "https://ghe.example.test", "corp.provider": "github"})
    )
    response = requests.Response()
    response.status_code = 403
    response.url = "https://ghe.example.test/api/v3/repos/o/r/releases"
    response.headers["X-RateLimit-Remaining"] = "0"

    def fail(self: Github) -> list[ReleaseInfo]:
        raise requests.HTTPError("403 Client Error", response=response)

    monkeypatch.setattr(Github, "list_releases", fail)

    with pytest.raises(SystemExit):
        cli.main(["release", "list", "corp/o/r"])

    err = capsys.readouterr().err
    assert "corp API rate limit exceeded (403 Client Error). Set corp.token with gitnest config" in err


def test_config_help_describes_custom_providers(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["config", "--help"])

    out = " ".join(capsys.readouterr().out.split())
    for text in ("api_url", "NAME.token", "GitHub Enterprise", "url/api/v3", "web and API hosts"):
        assert text in out
    for text in ("GH_TOKEN", "GITHUB_TOKEN (github.com only)", "GITLAB_TOKEN (gitlab.com only)", "take precedence"):
        assert text in out


def test_track_enterprise_commit_ids(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "gitnest.remotes.CONF", _Conf(entries={"corp.url": "https://ghe.example.test", "corp.provider": "github"})
    )
    called: dict[str, object] = {}

    def track_commit(self: Github, *commit_ids: str) -> list[CommitInfo]:
        called.update(name=self.name, api=self.api_url, ids=commit_ids)
        return [CommitInfo("abc123", "Add feature", "2026-07-04T00:00:00Z")]

    monkeypatch.setattr(Github, "track_commit", track_commit)

    cli.main(["track", "--repo", "corp/o/r", "abc123"])

    assert called == {"name": "corp", "api": "https://ghe.example.test/api/v3", "ids": ("abc123",)}


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["track", "HEAD"], "Commit IDs need --repo PROVIDER/OWNER/REPO: HEAD"),
        (["track"], "commit IDs with --repo PROVIDER/OWNER/REPO"),
        (["track", "--repo", "github/apple/swift-protobuf"], "At least one commit ID is required with --repo"),
        (["track", "--repo", "github/astral-sh/uv/0.5.0", "HEAD"], "--repo takes PROVIDER/OWNER/REPO"),
        (
            ["track", "--repo", "github/o/r", "https://github.com/o/r/commit/abc"],
            "--repo cannot be used with commit URLs",
        ),
        (["track", "--repo", "direct/acme/tool", "HEAD"], "no forge to query"),
    ],
)
def test_track_argument_errors(argv, message, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 1
    assert message in " ".join(capsys.readouterr().err.split())


@pytest.mark.parametrize("argv", [["track", "--owner", "o", "--repo", "r", "HEAD"], ["track", "--url", "x"]])
def test_track_old_flags_are_gone(argv, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2


def test_tag_latest_yaml_output(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        Github,
        "get_latest_tag",
        lambda self: TagInfo("v1.0.0", "abc123", "https://example.test/commit", {"ignored": True}),
    )

    cli.main(["tag", "--yaml", "latest", "github/apple/swift-protobuf"])

    assert yaml.safe_load(capsys.readouterr().out) == [
        {"name": "v1.0.0", "sha": "abc123", "url": "https://example.test/commit"}
    ]


def test_tag_get_accepts_url(monkeypatch, capsys) -> None:
    called: dict[str, object] = {}

    def get_tag(self: Github, tag: str | None) -> TagInfo:
        called["url"] = self.url
        called["tag"] = tag
        return TagInfo("v1.0.0", "abc123", "https://example.test/commit", {"ignored": True})

    monkeypatch.setattr(Github, "get_tag", get_tag)

    cli.main(["tag", "get", "https://github.com/apple/swift-protobuf/tree/v1.0.0"])

    assert called == {"url": "https://github.com/apple/swift-protobuf", "tag": "v1.0.0"}
    assert capsys.readouterr().out == "v1.0.0 abc123\n"


def test_tag_get_accepts_release_target(monkeypatch, capsys) -> None:
    called: dict[str, object] = {}

    def get_tag(self: Github, tag: str | None) -> TagInfo:
        called.update(url=self.url, tag=tag)
        return TagInfo(tag or "", "abc123", "https://example.test/commit", {})

    monkeypatch.setattr(Github, "get_tag", get_tag)

    cli.main(["tag", "get", "github/apple/swift-protobuf/cli/v1.0.0"])

    assert called == {"url": "https://github.com/apple/swift-protobuf", "tag": "cli/v1.0.0"}


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["release", "get", "github/astral-sh/uv"], "release get needs a tag: PROVIDER/OWNER/REPO/TAG"),
        (["tag", "get", "https://github.com/astral-sh/uv"], "tag get needs a tag"),
        (["tag", "list", "github/astral-sh/uv/0.5.0"], "gitnest tag get github/astral-sh/uv/0.5.0"),
        (["release", "latest", "github/astral-sh/uv/0.5.0"], "gitnest release get github/astral-sh/uv/0.5.0"),
        (["release", "latest", "github/astral-sh/uv/.zip"], "Lookups take no selector"),
        (["release", "list", "github/astral-sh/uv/*"], "Lookups take no selector"),
        (["tag", "get", "https://github.com/o/r/releases/download/v1/tool.zip"], "Lookups take no selector"),
        (["release", "get", "https://github.com/o/r/commit/abc"], "not a commit URL"),
        (["release", "list", "direct/acme/tool"], "direct apps are downloaded manually and have no forge to query"),
        (["tag", "list", "gitea/o/r"], "Tag lookup is not implemented for provider: gitea"),
        (["release", "list", "https://gitlab.gnome.org/GNOME/gtk"], "No provider is configured for host gitlab.gnome.org"),
    ],
)
def test_lookup_target_errors(argv, message, monkeypatch, capsys) -> None:
    def no_network(*args: object, **kwargs: object) -> None:
        pytest.fail("network access")

    monkeypatch.setattr(requests.Session, "request", no_network)

    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 1
    assert message in " ".join(capsys.readouterr().err.split())


def test_release_list_enterprise_target(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "gitnest.remotes.CONF", _Conf(entries={"corp.url": "https://ghe.example.test", "corp.provider": "github"})
    )
    seen: list[str | None] = []

    def list_releases(self: Github) -> list[ReleaseInfo]:
        seen.append(self.name)
        return [_release()]

    monkeypatch.setattr(Github, "list_releases", list_releases)

    cli.main(["release", "list", "corp/OWNER/REPO"])

    assert seen == ["corp"]
    assert capsys.readouterr().out == "v1.0.0 stable Version 1\n"


def test_release_list_prints_human(monkeypatch, capsys) -> None:
    monkeypatch.setattr(Github, "list_releases", lambda self: [_release()])

    cli.main(["release", "list", "github/apple/swift-protobuf"])

    assert capsys.readouterr().out == "v1.0.0 stable Version 1\n"


def test_release_get_accepts_url(monkeypatch, capsys) -> None:
    called: dict[str, object] = {}

    def get_release(self: Github, tag: str) -> ReleaseInfo:
        called["url"] = self.url
        called["tag"] = tag
        return _release()

    monkeypatch.setattr(Github, "get_release", get_release)

    cli.main(["release", "get", "https://github.com/apple/swift-protobuf/releases/tag/v1.0.0"])

    assert called == {"url": "https://github.com/apple/swift-protobuf", "tag": "v1.0.0"}
    assert capsys.readouterr().out == "v1.0.0 stable Version 1\n"


def test_download_command_prints_destination(monkeypatch, capsys, tmp_path) -> None:
    release = _release()
    download = DownloadInfo(
        path=tmp_path / "tool.tar.gz",
        source_url="https://example.test/tool.tar.gz",
        filename="tool.tar.gz",
        tag_name="v1.0.0",
        source="asset",
        size=12,
        release=release,
        asset=release.assets[0],
    )
    monkeypatch.setattr(Github, "download_asset", lambda self, tag, ext, **kwargs: download)

    cli.main(["download", "--ext", ".tar.gz", "github/apple/swift-protobuf"])

    # The library reports the download when it happens (see test_remotes); stdout carries no status.
    assert capsys.readouterr().out == ""


def _capture_download(monkeypatch, tmp_path, called: dict[str, object], selection=None) -> None:
    release = _release()
    download = DownloadInfo(
        path=tmp_path / "tool.tar.gz",
        source_url="https://example.test/tool.tar.gz",
        filename="tool.tar.gz",
        tag_name="v1.0.0",
        source="asset",
        size=12,
        release=release,
        asset=release.assets[0],
        selection=selection,
    )

    def download_asset(self: Github, tag: str | None, ext: str | None, **kwargs: object) -> DownloadInfo:
        called.update({"url": self.url, "tag": tag, "ext": ext, **kwargs})
        return download

    monkeypatch.setattr(Github, "download_asset", download_asset)


def test_download_asset_url_selects_exact_file(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}
    _capture_download(monkeypatch, tmp_path, called)

    cli.main(
        [
            "download",
            "https://github.com/apple/swift-protobuf/releases/download/v1.0.0/tool.tar.gz",
        ]
    )

    assert called["url"] == "https://github.com/apple/swift-protobuf"
    assert called["tag"] == "v1.0.0"
    assert called["ext"] is None
    assert called["filename"] == "tool.tar.gz"
    assert called["platform"] is None
    assert capsys.readouterr().out == ""


def test_download_release_url_without_ext_uses_platform_selection(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}
    selection = SelectionInputs(os="linux", arch="x86_64", libc="gnu")
    _capture_download(monkeypatch, tmp_path, called, selection=selection)

    cli.main(
        [
            "download",
            "https://github.com/apple/swift-protobuf/releases/tag/v1.0.0",
            "--asset-name",
            "musl",
            "--asset-name",
            "^debug",
        ]
    )

    assert called["tag"] == "v1.0.0"
    assert called["ext"] is None
    assert called["platform"] == Platform("linux", "x86_64", "gnu")
    assert called["filters"] == ("musl", "^debug")
    assert called["filename"] is None
    assert capsys.readouterr().out == ""


def test_download_platform_overrides(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}
    _capture_download(monkeypatch, tmp_path, called)

    cli.main(["download", "github/apple/swift-protobuf", "--os", "darwin", "--arch", "aarch64"])

    assert called["platform"] == Platform("macos", "arm64")


def test_download_archive_url_downloads_source_archive(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}
    _capture_download(monkeypatch, tmp_path, called)

    cli.main(["download", "https://github.com/apple/swift-protobuf/archive/refs/tags/v1.0.0.zip"])

    assert called["ext"] == ".zip"
    assert called["source_archive"] is True


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (
            ["https://github.com/apple/swift-protobuf/releases/download/v1.0.0/tool.zip", "--os", "linux"],
            "--os cannot be used with a URL that names a file",
        ),
        (["https://github.com/apple/swift-protobuf/commit/abc"], "Commit URLs cannot be downloaded"),
        (["github/apple/swift-protobuf", "--arch", "sparc"], "Unknown architecture: sparc"),
        (["--ext", ".zip", "github/apple/swift-protobuf/.tar.gz"], "its selector already sets the asset kind"),
        (["--ext", ".zip", "github/apple/swift-protobuf/*musl*"], "its selector already sets the asset kind"),
        (["apple/swift-protobuf"], "Did you mean github/apple/swift-protobuf?"),
        (["github/apple/swift-protobuf/.zip/v1"], "PROVIDER/OWNER/REPO[/TAG][/SELECTOR]"),
        (["gitea/apple/swift-protobuf"], "Download is not implemented for provider: gitea"),
    ],
)
def test_download_rejects_invalid_selection(argv, message, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["download", *argv])
    assert exc.value.code == 1
    assert message in capsys.readouterr().err


def _resolution() -> AssetResolution:
    release = _release()
    other = AssetInfo(
        id=8,
        name="tool-darwin-arm64.tar.gz",
        size=1,
        download_url="https://example.test/tool-darwin-arm64.tar.gz",
        content_type=None,
        created_at=None,
        updated_at=None,
        raw={},
    )
    assets = (*release.assets, other)
    target = Platform("linux", "x86_64", "gnu")
    selection = select_assets(assets, target)
    return AssetResolution(
        release=release,
        inputs=SelectionInputs(os="linux", arch="x86_64", libc="gnu"),
        selection=selection,
    )


def test_download_dry_run_prints_report_without_downloading(monkeypatch, capsys) -> None:
    monkeypatch.setattr(Github, "resolve_asset", lambda self, *args, **kwargs: _resolution())
    monkeypatch.setattr(Github, "download_asset", lambda *args, **kwargs: pytest.fail("downloaded"))

    cli.main(["download", "--dry-run", "github/apple/swift-protobuf"])

    assert capsys.readouterr().out == (
        "Release v1.0.0 for linux/x86_64 (gnu)\n"
        "  selected   tool.tar.gz\n"
        "  excluded   tool-darwin-arm64.tar.gz (built for macos)\n"
        "Result: selected tool.tar.gz\n"
        "Digest: none available; the file would be unverified\n"
    )


def test_download_dry_run_yaml(monkeypatch, capsys) -> None:
    monkeypatch.setattr(Github, "resolve_asset", lambda self, *args, **kwargs: _resolution())

    cli.main(["download", "--yaml", "--dry-run", "https://github.com/apple/swift-protobuf"])

    report = yaml.safe_load(capsys.readouterr().out)
    assert report["result"] == "selected"
    assert report["selected"] == "tool.tar.gz"
    assert report["platform"] == {"os": "linux", "arch": "x86_64", "libc": "gnu"}
    assert report["assets"][1] == {"name": "tool-darwin-arm64.tar.gz", "label": None, "status": "excluded", "reason": "built for macos"}


@pytest.mark.parametrize("flag", ["--owner", "--url", "--repo"])
def test_lookup_old_flags_are_gone(flag, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["release", "latest", flag, "x", "github/apple/swift-protobuf"])
    assert exc.value.code == 2


def test_install_command_uses_keep_source(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(
        path: str,
        *,
        keep_source: bool,
        untrusted: bool,
        provider: str | None,
        owner: str | None,
        repo: str | None,
        tag: str | None,
        links: tuple[tuple[str, str], ...] | None,
        no_links: bool,
        venv: str | None,
        pipx: bool,
        pipx_suffix: str | None,
        ignore_platform: bool,
        update: bool,
        new_tag: str | None,
        install_id: str | None,
        origin: str | None = None,
        icon: str | None = None,
        sha256: str | None = None,
        require_digest: bool | None = None,
    ) -> InstallInfo:
        called["path"] = path
        called["keep_source"] = keep_source
        called["untrusted"] = untrusted
        called["provider"] = provider
        called["owner"] = owner
        called["repo"] = repo
        called["tag"] = tag
        called["links"] = links
        called["no_links"] = no_links
        called["venv"] = venv
        called["pipx"] = pipx
        called["pipx_suffix"] = pipx_suffix
        called["ignore_platform"] = ignore_platform
        called["update"] = update
        called["new_tag"] = new_tag
        called["install_id"] = install_id
        return InstallInfo(
            source_path=Path(path),
            destination=tmp_path / "apps",
            extracted_paths=(tmp_path / "apps" / "tool",),
            kind="archive",
            keep_source=keep_source,
            source_removed=not keep_source,
        )

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(["install", "--keep-source", "tool.zip"])

    assert called == {
        "path": "tool.zip",
        "keep_source": True,
        "untrusted": False,
        "provider": None,
        "owner": None,
        "repo": None,
        "tag": None,
        "links": None,
        "no_links": False,
        "venv": None,
        "pipx": False,
        "pipx_suffix": None,
        "ignore_platform": False,
        "update": False,
        "new_tag": None,
        "install_id": None,
    }
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{SUCCESS} Installed tool.zip as archive into {tmp_path / 'apps'}\n"


def test_install_command_passes_untrusted_context(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(
        path: str,
        *,
        keep_source: bool,
        untrusted: bool,
        provider: str | None,
        owner: str | None,
        repo: str | None,
        tag: str | None,
        links: tuple[tuple[str, str], ...] | None,
        no_links: bool,
        venv: str | None,
        pipx: bool,
        pipx_suffix: str | None,
        ignore_platform: bool,
        update: bool,
        new_tag: str | None,
        install_id: str | None,
        origin: str | None = None,
        icon: str | None = None,
        sha256: str | None = None,
        require_digest: bool | None = None,
    ) -> InstallInfo:
        called.update(
            {
                "path": path,
                "keep_source": keep_source,
                "untrusted": untrusted,
                "provider": provider,
                "owner": owner,
                "repo": repo,
                "tag": tag,
                "links": links,
                "no_links": no_links,
                "venv": venv,
                "pipx": pipx,
                "pipx_suffix": pipx_suffix,
                "ignore_platform": ignore_platform,
                "update": update,
                "new_tag": new_tag,
                "install_id": install_id,
            }
        )
        return InstallInfo(
            source_path=Path(path),
            destination=tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0",
            extracted_paths=(),
            kind="archive",
        )

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(
        [
            "install",
            "--untrusted",
            "--from",
            "github/apple/swift-protobuf/v1.0.0",
            "tool.zip",
        ]
    )

    assert called == {
        "path": "tool.zip",
        "keep_source": False,
        "untrusted": True,
        "provider": "github",
        "owner": "apple",
        "repo": "swift-protobuf",
        "tag": "v1.0.0",
        "links": None,
        "no_links": False,
        "venv": None,
        "pipx": False,
        "pipx_suffix": None,
        "ignore_platform": False,
        "update": False,
        "new_tag": None,
        "install_id": None,
    }


def test_install_command_passes_link_specs(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(
        path: str,
        *,
        keep_source: bool,
        untrusted: bool,
        provider: str | None,
        owner: str | None,
        repo: str | None,
        tag: str | None,
        links: tuple[tuple[str, str], ...] | None,
        no_links: bool,
        venv: str | None,
        pipx: bool,
        pipx_suffix: str | None,
        ignore_platform: bool,
        update: bool,
        new_tag: str | None,
        install_id: str | None,
        origin: str | None = None,
        icon: str | None = None,
        sha256: str | None = None,
        require_digest: bool | None = None,
    ) -> InstallInfo:
        called.update(
            {
                "path": path,
                "links": links,
                "no_links": no_links,
                "venv": venv,
                "pipx": pipx,
                "pipx_suffix": pipx_suffix,
                "ignore_platform": ignore_platform,
                "update": update,
                "new_tag": new_tag,
                "install_id": install_id,
            }
        )
        return InstallInfo(
            source_path=Path(path),
            destination=tmp_path / "apps",
            extracted_paths=(),
            kind="archive",
            keep_source=keep_source,
        )

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(
        [
            "install",
            "--link",
            "Toolbox:bin/tool",
            "-l",
            "Other:bin/other",
            "tool.zip",
        ]
    )

    assert called == {
        "path": "tool.zip",
        "links": (("Toolbox", "bin/tool"), ("Other", "bin/other")),
        "no_links": False,
        "venv": None,
        "pipx": False,
        "pipx_suffix": None,
        "ignore_platform": False,
        "update": False,
        "new_tag": None,
        "install_id": None,
    }


def test_install_command_passes_no_links(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(
        path: str,
        *,
        keep_source: bool,
        untrusted: bool,
        provider: str | None,
        owner: str | None,
        repo: str | None,
        tag: str | None,
        links: tuple[tuple[str, str], ...] | None,
        no_links: bool,
        venv: str | None,
        pipx: bool,
        pipx_suffix: str | None,
        ignore_platform: bool,
        update: bool,
        new_tag: str | None,
        install_id: str | None,
        origin: str | None = None,
        icon: str | None = None,
        sha256: str | None = None,
        require_digest: bool | None = None,
    ) -> InstallInfo:
        called.update(
            {
                "path": path,
                "links": links,
                "no_links": no_links,
                "venv": venv,
                "pipx": pipx,
                "pipx_suffix": pipx_suffix,
                "ignore_platform": ignore_platform,
                "update": update,
                "new_tag": new_tag,
                "install_id": install_id,
            }
        )
        return InstallInfo(
            source_path=Path(path),
            destination=tmp_path / "apps",
            extracted_paths=(),
            kind="archive",
            keep_source=keep_source,
        )

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(["install", "--no-links", "tool.zip"])

    assert called == {
        "path": "tool.zip",
        "links": None,
        "no_links": True,
        "venv": None,
        "pipx": False,
        "pipx_suffix": None,
        "ignore_platform": False,
        "update": False,
        "new_tag": None,
        "install_id": None,
    }


def test_install_command_passes_venv(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(
        path: str,
        *,
        keep_source: bool,
        untrusted: bool,
        provider: str | None,
        owner: str | None,
        repo: str | None,
        tag: str | None,
        links: tuple[tuple[str, str], ...] | None,
        no_links: bool,
        venv: str | None,
        pipx: bool,
        pipx_suffix: str | None,
        ignore_platform: bool,
        update: bool,
        new_tag: str | None,
        install_id: str | None,
        origin: str | None = None,
        icon: str | None = None,
        sha256: str | None = None,
        require_digest: bool | None = None,
    ) -> InstallInfo:
        called.update(
            {
                "path": path,
                "venv": venv,
                "pipx": pipx,
                "pipx_suffix": pipx_suffix,
                "ignore_platform": ignore_platform,
                "update": update,
                "new_tag": new_tag,
                "install_id": install_id,
            }
        )
        return InstallInfo(
            source_path=Path(path),
            destination=tmp_path / "apps",
            extracted_paths=(),
            kind="python_wheel",
            keep_source=keep_source,
        )

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(["install", "--venv", "venv", "tool.whl"])

    assert called == {
        "path": "tool.whl",
        "venv": "venv",
        "pipx": False,
        "pipx_suffix": None,
        "ignore_platform": False,
        "update": False,
        "new_tag": None,
        "install_id": None,
    }


def test_install_command_passes_pipx_options(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(
        path: str,
        *,
        keep_source: bool,
        untrusted: bool,
        provider: str | None,
        owner: str | None,
        repo: str | None,
        tag: str | None,
        links: tuple[tuple[str, str], ...] | None,
        no_links: bool,
        venv: str | None,
        pipx: bool,
        pipx_suffix: str | None,
        ignore_platform: bool,
        update: bool,
        new_tag: str | None,
        install_id: str | None,
        origin: str | None = None,
        icon: str | None = None,
        sha256: str | None = None,
        require_digest: bool | None = None,
    ) -> InstallInfo:
        called.update(
            {
                "path": path,
                "pipx": pipx,
                "pipx_suffix": pipx_suffix,
                "ignore_platform": ignore_platform,
                "update": update,
                "new_tag": new_tag,
                "install_id": install_id,
            }
        )
        return InstallInfo(
            source_path=Path(path),
            destination=tmp_path / "apps",
            extracted_paths=(),
            kind="pipx",
            keep_source=keep_source,
        )

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(["install", "--pipx", "--suffix", "tool", "tool.tar.gz"])

    assert called == {
        "path": "tool.tar.gz",
        "pipx": True,
        "pipx_suffix": "tool",
        "ignore_platform": False,
        "update": False,
        "new_tag": None,
        "install_id": None,
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("joplin", ("joplin", None)),
        ("a:b", ("a", "b")),
        ("rg:C:\\tools\\rg.exe", ("rg", "C:\\tools\\rg.exe")),
    ],
)
def test_parse_link_accepts_a_name_with_or_without_a_path(value: str, expected: tuple[str, str | None]) -> None:
    assert cli._parse_link(value) == expected


@pytest.mark.parametrize("value", ["a:", ":b", ":"])
def test_install_command_rejects_invalid_link(capsys, value: str) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "--link", value, "tool.zip"])
    assert exc.value.code == 1
    assert "NAME or NAME:PATH" in capsys.readouterr().err


def test_install_command_passes_name_only_links(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(path: str, **kwargs: object) -> InstallInfo:
        called["links"] = kwargs["links"]
        return InstallInfo(
            source_path=Path(path), destination=tmp_path / "apps", extracted_paths=(), kind="archive", keep_source=False
        )

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(["install", "-l", "tool", "--link", "helper:libexec/helper", "tool.zip"])

    assert called["links"] == (("tool", None), ("helper", "libexec/helper"))


def test_link_help_shows_the_optional_path(capsys) -> None:
    for command in ("install", "switch"):
        with pytest.raises(SystemExit):
            cli.main([command, "--help"])
        out = " ".join(capsys.readouterr().out.split())
        assert "--link NAME[:PATH]" in out


def test_icon_help_describes_detection_and_scope(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["install", "--help"])
    install_help = " ".join(capsys.readouterr().out.split())
    with pytest.raises(SystemExit):
        cli.main(["switch", "--help"])
    switch_help = " ".join(capsys.readouterr().out.split())

    assert "--icon PATH" in install_help
    assert "--appimage-extract" in install_help
    assert "share/icons/hicolor" in install_help
    assert "updates keep an --icon image" in install_help
    assert "Windows and macOS shortcuts carry no icon" in install_help
    assert "--icon PATH" in switch_help
    assert "with the active TAG it only rewrites its shortcuts" in switch_help
    assert "ignored with a note on Windows and macOS" in switch_help


def test_install_command_rejects_link_with_no_links(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "--link", "Toolbox:bin/tool", "--no-links", "tool.zip"])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not allowed with argument" in captured.err
    assert "Traceback" not in captured.err


def test_install_command_rejects_old_shortcut_flags() -> None:
    with pytest.raises(SystemExit):
        cli.main(["install", "--shortcut", "Toolbox:bin/tool", "tool.zip"])
    with pytest.raises(SystemExit):
        cli.main(["install", "--no-shortcuts", "tool.zip"])


def test_install_command_requires_context_with_untrusted(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "--untrusted", "tool.zip"])
    assert exc.value.code == 1
    assert "--untrusted requires --from PROVIDER/OWNER/REPO/TAG" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--from", "github/apple/swift-protobuf/v1.0.0"], "--from requires --untrusted"),
        (["--untrusted", "--from", "github/apple/swift-protobuf"], "--from needs a tag"),
        (["--untrusted", "--from", "github/apple/swift-protobuf/v1.0.0/.zip"], "--from names a release, not an asset"),
        (["--untrusted", "--from", "github/apple/swift-protobuf/v1.0.0/*"], "--from names a release, not an asset"),
        (["--untrusted", "--from", "https://github.com/apple/swift-protobuf"], "not a URL"),
        (["--untrusted", "--from", "apple/swift-protobuf/v1"], "Unknown provider"),
        (["--tag", "v1.0.0"], "can only be used with --update"),
        (["--owner", "apple"], "unrecognized arguments"),
        (["--new-tag", "v2"], "unrecognized arguments"),
    ],
)
def test_install_command_from_constraints(argv, message, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["install", *argv, "tool.zip"])
    assert exc.value.code in {1, 2}
    assert message in capsys.readouterr().err


def test_install_update_command_passes_update_options(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(
        path: str,
        *,
        keep_source: bool,
        untrusted: bool,
        provider: str | None,
        owner: str | None,
        repo: str | None,
        tag: str | None,
        links: tuple[tuple[str, str], ...] | None,
        no_links: bool,
        venv: str | None,
        pipx: bool,
        pipx_suffix: str | None,
        ignore_platform: bool,
        update: bool,
        new_tag: str | None,
        install_id: str | None,
        origin: str | None = None,
        icon: str | None = None,
        sha256: str | None = None,
        require_digest: bool | None = None,
    ) -> UpdateInfo:
        called.update(
            {
                "path": path,
                "keep_source": keep_source,
                "untrusted": untrusted,
                "provider": provider,
                "owner": owner,
                "repo": repo,
                "tag": tag,
                "links": links,
                "no_links": no_links,
                "venv": venv,
                "pipx": pipx,
                "pipx_suffix": pipx_suffix,
                "ignore_platform": ignore_platform,
                "update": update,
                "new_tag": new_tag,
                "install_id": install_id,
            }
        )
        install_info = InstallInfo(
            source_path=Path(path),
            destination=tmp_path / "apps" / "apple" / "swift-protobuf" / "v2.0.0",
            extracted_paths=(),
            kind="archive",
        )
        return UpdateInfo(
            provider="github",
            owner="apple",
            repo="swift-protobuf",
            new_tag="v2.0.0",
            install=install_info,
            switch=SwitchInfo(
                provider="github", owner="apple", repo="swift-protobuf", tag="v2.0.0", install_id="new-id",
                previous_tag="v1.0.0", previous_install_id="old-id", link_paths=(tmp_path / "bin" / "Toolbox",),
            ),
        )

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(
        [
            "install",
            "--update",
            "--keep-source",
            "--tag",
            "v1.0.0",
            "--id",
            "old-id",
            "--link",
            "Toolbox:bin/tool",
            str(tmp_path / "tool.zip"),
        ]
    )

    assert called == {
        "path": str(tmp_path / "tool.zip"),
        "keep_source": True,
        "untrusted": False,
        "provider": None,
        "owner": None,
        "repo": None,
        "tag": "v1.0.0",
        "links": (("Toolbox", "bin/tool"),),
        "no_links": False,
        "venv": None,
        "pipx": False,
        "pipx_suffix": None,
        "ignore_platform": False,
        "update": True,
        "new_tag": None,
        "install_id": "old-id",
    }
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"{SUCCESS} Updated github/apple/swift-protobuf to v2.0.0 as archive into ")
    assert f"{INFO} github/apple/swift-protobuf v2.0.0 is now active (was v1.0.0)\n" in captured.err
    assert f"{INFO} Launcher {tmp_path / 'bin' / 'Toolbox'}\n" in captured.err


def test_install_update_command_requires_new_tag_for_untrusted(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "--update", "--untrusted", "--from", "github/apple/swift-protobuf", "tool.zip"])
    assert exc.value.code == 1
    assert "--from needs a tag" in capsys.readouterr().err


def test_install_untrusted_update_uses_from_tag_as_new_tag(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(path: str, **kwargs: object) -> InstallInfo:
        called.update(kwargs)
        return InstallInfo(source_path=Path(path), destination=tmp_path, extracted_paths=(), kind="archive")

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(
        ["install", "--update", "--untrusted", "--from", "github/apple/swift-protobuf/v2.0.0", "--tag", "v1.0.0", "a.zip"]
    )

    assert (called["provider"], called["owner"], called["repo"]) == ("github", "apple", "swift-protobuf")
    assert (called["tag"], called["new_tag"], called["update"]) == ("v1.0.0", "v2.0.0", True)


def test_uninstall_command_passes_selectors(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_uninstall(
        name: str,
        *,
        keep_source: bool,
        tag: str | None,
        install_id: str | None,
        confirm: bool,
        yes: bool,
    ) -> UninstallInfo:
        called.update(
            {
                "name": name,
                "keep_source": keep_source,
                "tag": tag,
                "install_id": install_id,
                "confirm": confirm,
                "yes": yes,
            }
        )
        return UninstallInfo(
            name=name,
            provider="github",
            owner="apple",
            repo="swift-protobuf",
            removed=(
                RemovedVersionInfo(
                    tag="v1.0.0",
                    install_id="record-1",
                    destination=tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0",
                    removed_paths=(tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0",),
                    metadata_removed=True,
                ),
            ),
        )

    monkeypatch.setattr(cli, "uninstall", fake_uninstall)

    cli.main(["uninstall", "--keep-source", "--tag", "v1.0.0", "--id", "record-1", "swift-protobuf"])

    assert called == {
        "name": "swift-protobuf",
        "keep_source": True,
        "tag": "v1.0.0",
        "install_id": "record-1",
        "confirm": False,
        "yes": False,
    }
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{SUCCESS} Uninstalled github/apple/swift-protobuf v1.0.0 (id record-1)\n"


def test_uninstall_command_prints_yaml(monkeypatch, capsys, tmp_path) -> None:
    destination = tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0"
    info = UninstallInfo(
        name="swift-protobuf",
        provider="github",
        owner="apple",
        repo="swift-protobuf",
        removed=(
            RemovedVersionInfo(
                tag="v1.0.0",
                install_id="record-1",
                destination=destination,
                keep_source=True,
                kept_paths=(destination,),
                pipx_name="tool",
                pipx_process_id=123,
                pipx_exit_code=0,
                metadata_removed=True,
            ),
        ),
    )
    monkeypatch.setattr(cli, "uninstall", lambda name, **kwargs: info)

    cli.main(["uninstall", "--yaml", "swift-protobuf"])

    assert yaml.safe_load(capsys.readouterr().out) == {
        "name": "swift-protobuf",
        "provider": "github",
        "owner": "apple",
        "repo": "swift-protobuf",
        "removed": [
            {
                "tag": "v1.0.0",
                "install_id": "record-1",
                "destination": str(destination),
                "keep_source": True,
                "removed_paths": [],
                "kept_paths": [str(destination)],
                "missing_paths": [],
                "pipx_name": "tool",
                "pipx_process_id": 123,
                "pipx_exit_code": 0,
                "metadata_removed": True,
                "notes": [],
                "handoff": None,
            }
        ],
        "promoted": None,
        "notes": [],
    }


def test_list_command_prints_empty_panel(monkeypatch, capsys, tmp_path) -> None:
    info = AppListInfo(app_dir=tmp_path / "apps", installed_only=False, providers=())
    monkeypatch.setattr(cli, "list_apps", lambda *, installed: info)

    cli.main(["list"])

    assert "No apps found." in capsys.readouterr().out


def test_list_command_prints_grouped_yaml(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}
    item = ListItemInfo(
        name="v1.0.0",
        kind="archive",
        path=tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0",
        installed=True,
        install_id="record-1",
        destination=tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0",
        origin="https://sourceforge.net/projects/tool/files/tool.zip",
    )
    info = AppListInfo(
        app_dir=tmp_path / "apps",
        installed_only=True,
        providers=(
            ProviderListInfo(
                name="github",
                owners=(
                    OwnerListInfo(
                        name="apple",
                        repos=(
                            RepoListInfo(
                                owner="apple",
                                name="swift-protobuf",
                                tags=(
                                    TagListInfo(
                                        name="v1.0.0",
                                        path=tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0",
                                        items=(item,),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )

    def fake_list_apps(*, installed: bool) -> AppListInfo:
        called["installed"] = installed
        return info

    monkeypatch.setattr(cli, "list_apps", fake_list_apps)

    cli.main(["list", "--installed", "--yaml"])

    assert called == {"installed": True}
    assert yaml.safe_load(capsys.readouterr().out) == {
        "app_dir": str(tmp_path / "apps"),
        "installed_only": True,
        "providers": [
            {
                "name": "github",
                "owners": [
                    {
                        "name": "apple",
                        "repos": [
                            {
                                "owner": "apple",
                                "name": "swift-protobuf",
                                "tags": [
                                    {
                                        "name": "v1.0.0",
                                        "path": str(tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0"),
                                        "items": [
                                            {
                                                "name": "v1.0.0",
                                                "kind": "archive",
                                                "path": str(
                                                    tmp_path
                                                    / "apps"
                                                    / "apple"
                                                    / "swift-protobuf"
                                                    / "v1.0.0"
                                                ),
                                                "installed": True,
                                                "missing": False,
                                                "install_id": "record-1",
                                                "source_path": None,
                                                "destination": str(
                                                    tmp_path
                                                    / "apps"
                                                    / "apple"
                                                    / "swift-protobuf"
                                                    / "v1.0.0"
                                                ),
                                                "content_counts": None,
                                                "selection": None,
                                                "package_name": None,
                                                "package_version": None,
                                                "package_manager": None,
                                                "origin": "https://sourceforge.net/projects/tool/files/tool.zip",
                                                "active": False,
                                                "verified": None,
                                                "programs": [],
                                                "verification": None,
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
        "notes": [],
    }


def test_ensurepath_command_prints_human_output(monkeypatch, capsys, tmp_path) -> None:
    info = EnsurePathInfo(
        target_path=tmp_path / "bin",
        changed=True,
        already_configured=False,
        method="shell_file",
        modified_path=tmp_path / "home" / ".bashrc",
    )
    monkeypatch.setattr(cli, "ensure_path", lambda: info)

    cli.main(["ensurepath"])

    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"{SUCCESS} Added {info.target_path} to PATH via {info.modified_path}\n" in captured.err


def test_ensurepath_command_prints_yaml_output(monkeypatch, capsys, tmp_path) -> None:
    info = EnsurePathInfo(
        target_path=tmp_path / "bin",
        changed=False,
        already_configured=True,
        method="environment",
    )
    monkeypatch.setattr(cli, "ensure_path", lambda: info)

    cli.main(["ensurepath", "--yaml"])

    assert yaml.safe_load(capsys.readouterr().out) == {
        "target_path": str(info.target_path),
        "changed": False,
        "already_configured": True,
        "method": "environment",
        "modified_path": None,
        "registry_key": None,
        "notes": [],
    }


def test_config_command_opens_editor_and_prints_path(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}
    config_path = tmp_path / "conf.yaml"

    class FakeConf:
        path = config_path
        system_paths = (tmp_path / "missing" / "conf.yaml",)

        def edit_file(self) -> FakeConf:
            called["opened"] = True
            return self

    monkeypatch.setattr(cli, "CONF", FakeConf())

    cli.main(["config"])

    assert called == {"opened": True}
    assert capsys.readouterr().err == f"{INFO} Configuration editor closed: {config_path}\n"


def test_config_command_prints_yaml_metadata(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}
    config_path = tmp_path / "conf.yaml"

    class FakeConf:
        path = config_path
        system_paths = ()

        def edit_file(self) -> FakeConf:
            called["opened"] = True
            return self

    monkeypatch.setattr(cli, "CONF", FakeConf())

    cli.main(["config", "--yaml"])

    assert called == {"opened": True}
    assert yaml.safe_load(capsys.readouterr().out) == {
        "path": str(config_path),
        "system_paths": [],
    }


def test_config_command_reports_existing_system_files(monkeypatch, capsys, tmp_path) -> None:
    site = tmp_path / "etc-xdg" / "gitnest" / "conf.yaml"
    site.parent.mkdir(parents=True)
    site.write_text("APP_DIR: /opt/apps\n")

    class FakeConf:
        path = tmp_path / "conf.yaml"
        system_paths = (site, tmp_path / "other" / "gitnest" / "conf.yaml")

        def edit_file(self) -> FakeConf:
            return self

    monkeypatch.setattr(cli, "CONF", FakeConf())

    cli.main(["config"])
    assert capsys.readouterr().err == (
        f"{INFO} Configuration editor closed: {tmp_path / 'conf.yaml'}\n"
        f"{INFO} System configuration (applies below the user file): {site}\n"
    )

    cli.main(["config", "--yaml"])
    assert yaml.safe_load(capsys.readouterr().out)["system_paths"] == [str(site)]


def _download_install_info(tmp_path: Path, *, reused: bool = False, update: bool = False) -> DownloadInstallInfo:
    release = _release()
    path = tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0" / "tool.tar.gz"
    download = DownloadInfo(
        path=path,
        source_url="https://example.test/tool.tar.gz",
        filename="tool.tar.gz",
        tag_name="v1.0.0",
        source="asset",
        size=12,
        release=release,
        asset=release.assets[0],
        reused=reused,
        selection=SelectionInputs(
            os="linux", arch="x86_64", libc="gnu", source_url="https://github.com/apple/swift-protobuf"
        ),
    )
    installed = InstallInfo(
        source_path=path,
        destination=path.parent,
        extracted_paths=(),
        kind="archive",
        source_removed=True,
    )
    if update:
        updated = UpdateInfo(
            provider="github",
            owner="apple",
            repo="swift-protobuf",
            new_tag="v1.0.0",
            install=installed,
            removed=(RemovedVersionInfo(tag="v0.9.0", install_id="old", destination=path.parent, metadata_removed=True),),
        )
        return DownloadInstallInfo(download=download, update=updated)
    return DownloadInstallInfo(download=download, install=installed)


def test_install_download_calls_install_from_url(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install_from_url(url: str, **kwargs: object) -> DownloadInstallInfo:
        called.update({"url": url, **kwargs})
        return _download_install_info(tmp_path)

    monkeypatch.setattr(cli, "install_from_url", fake_install_from_url)
    monkeypatch.setattr(cli, "install", lambda *args, **kwargs: pytest.fail("local install called"))

    cli.main(["install", "-D", "https://github.com/apple/swift-protobuf", "--asset-name", "musl", "--no-links"])

    assert called["url"] == "https://github.com/apple/swift-protobuf"
    assert called["filters"] == ("musl",)
    assert called["target_os"] is None
    assert called["no_links"] is True
    assert called["update"] is False
    path = tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0" / "tool.tar.gz"
    captured = capsys.readouterr()
    assert captured.out == ""
    # Selection and download are logged by the (mocked) library; the CLI adds the result.
    assert captured.err == f"{SUCCESS} Installed tool.tar.gz as archive into {path.parent}\n"


def test_install_download_reports_reuse_and_update(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install_from_url(url: str, **kwargs: object) -> DownloadInstallInfo:
        called.update(kwargs)
        return _download_install_info(tmp_path, reused=True, update=True)

    monkeypatch.setattr(cli, "install_from_url", fake_install_from_url)

    cli.main(["install", "--update", "--id", "old", "-D", "https://github.com/apple/swift-protobuf"])

    assert called["update"] is True
    assert called["install_id"] == "old"
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"{SUCCESS} Updated github/apple/swift-protobuf to v1.0.0 as archive into" in captured.err
    assert f"{INFO} Removed github/apple/swift-protobuf v0.9.0 (id old)\n" in captured.err


def test_install_download_yaml_has_download_and_install_keys(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setattr(cli, "install_from_url", lambda url, **kwargs: _download_install_info(tmp_path))

    cli.main(["install", "--yaml", "-D", "https://github.com/apple/swift-protobuf"])

    payload = yaml.safe_load(capsys.readouterr().out)
    assert set(payload) == {"download", "install"}
    assert payload["download"]["filename"] == "tool.tar.gz"
    assert payload["download"]["reused"] is False
    assert payload["download"]["selection"]["source_url"] == "https://github.com/apple/swift-protobuf"
    assert payload["install"]["kind"] == "archive"


def test_install_download_dry_run_uses_resolution(monkeypatch, capsys) -> None:
    called: dict[str, object] = {}

    def fake_resolve(url: str, **kwargs: object) -> AssetResolution:
        called.update({"url": url, **kwargs})
        return _resolution()

    monkeypatch.setattr(cli, "resolve_install_url", fake_resolve)
    monkeypatch.setattr(cli, "install_from_url", lambda *args, **kwargs: pytest.fail("installed"))

    cli.main(["install", "-D", "--dry-run", "--os", "linux", "https://github.com/apple/swift-protobuf"])

    assert called["target_os"] == "linux"
    assert "Result: selected tool.tar.gz" in capsys.readouterr().out


def test_install_url_without_download_flag_suggests_d(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "install", lambda *args, **kwargs: pytest.fail("install called"))

    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "https://github.com/OWNER/REPO"])

    assert exc.value.code == 1
    assert "gitnest install -D https://github.com/OWNER/REPO" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["-D", "--tag", "v1.0.0", "https://github.com/o/r"], "the version comes from the target"),
        (["-D", "--untrusted", "https://github.com/o/r"], "-D/--download cannot be used with --untrusted"),
        (["-D", "--from", "github/o/r/v1", "github/o/r"], "-D/--download cannot be used with --from"),
        (["-D", "--id", "x", "https://github.com/o/r"], "--id can only be used with --update"),
        (["--asset-name", "musl", "./app.tar.gz"], "--asset-name requires -D/--download"),
        (["--os", "linux", "--dry-run", "./app.tar.gz"], "--os, --dry-run require -D/--download"),
    ],
)
def test_install_download_option_constraints(argv, message, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["install", *argv])
    assert exc.value.code == 1
    assert message in capsys.readouterr().err


def test_install_help_shows_one_step_install(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["install", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "-D, --download" in out
    assert "gitnest install -D https://github.com/OWNER/REPO" in out
    assert "--dry-run" in out


def test_download_dry_run_names_deciding_and_ignored_preferences(monkeypatch, capsys) -> None:
    from gitnest.platforms import AssetPreferences

    def asset(asset_id: int, name: str) -> AssetInfo:
        return AssetInfo(
            id=asset_id, name=name, size=1, download_url=f"https://example.test/{name}",
            content_type=None, created_at=None, updated_at=None, raw={},
        )

    assets = (asset(1, "nvim-linux64.tar.gz"), asset(2, "nvim.appimage"))
    selection = select_assets(
        assets, Platform("linux", "x86_64", "gnu"), preferences=AssetPreferences(extensions=(".exe", ".AppImage"))
    )
    resolution = AssetResolution(
        release=_release(), inputs=SelectionInputs(os="linux", arch="x86_64", libc="gnu"), selection=selection
    )
    monkeypatch.setattr(Github, "resolve_asset", lambda self, *args, **kwargs: resolution)

    cli.main(["download", "--dry-run", "github/apple/swift-protobuf"])

    out = capsys.readouterr().out
    assert "Decided by preference: .appimage" in out
    assert "Ignored on linux: .exe" in out
    assert "  excluded   nvim-linux64.tar.gz (not the preferred .appimage kind)" in out
    assert "Result: selected nvim.appimage" in out


# --- system package handoff ---------------------------------------------------


def _handoff_info(tmp_path: Path) -> DownloadInstallInfo:
    info = _download_install_info(tmp_path)
    path = tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.2.0" / "app_1.2.0_amd64.deb"
    download = DownloadInfo(
        path=path, source_url="https://example.test/app.deb", filename=path.name, tag_name="v1.2.0",
        source="asset", size=3, release=info.download.release, asset=None,
    )
    handoff = HandoffInfo(
        package_manager="apt",
        command=f"sudo apt install {path} && gitnest install --confirm {path}",
        confirm_command=f"gitnest install --confirm {path}",
    )
    return DownloadInstallInfo(download=download, handoff=handoff)


def test_install_download_prints_package_handoff(monkeypatch, capsys, tmp_path) -> None:
    info = _handoff_info(tmp_path)
    monkeypatch.setattr(cli, "install_from_url", lambda url, **kwargs: info)

    cli.main(["install", "-D", "--ext", ".deb", "https://github.com/apple/swift-protobuf"])

    path = info.download.path
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"{WARNING} gitnest does not install system packages. Run:")
    assert f"sudo apt install {path} && gitnest install --confirm {path}" in captured.err


def test_install_download_handoff_yaml(monkeypatch, capsys, tmp_path) -> None:
    info = _handoff_info(tmp_path)
    monkeypatch.setattr(cli, "install_from_url", lambda url, **kwargs: info)

    cli.main(["install", "--yaml", "-D", "https://github.com/apple/swift-protobuf"])

    payload = yaml.safe_load(capsys.readouterr().out)
    assert set(payload) == {"download", "handoff"}
    assert payload["handoff"] == {
        "kind": "system_package",
        "package_manager": "apt",
        "command": info.handoff.command,
        "confirm_command": info.handoff.confirm_command,
        "package_name": None,
        "installer_command": None,
    }


def test_local_deb_install_exits_1_with_command(monkeypatch, capsys, tmp_path) -> None:
    from gitnest import syspkg, utils

    class _AppConf:
        def get(self, key):
            return tmp_path / "apps" if key == "APP_DIR" else None

    monkeypatch.setattr(utils, "CONF", _AppConf())
    monkeypatch.setattr(syspkg, "detect_linux_family", lambda: "debian")
    path = tmp_path / "apps" / "github" / "apple" / "swift-protobuf" / "v1.2.0" / "app_1.2.0_amd64.deb"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"deb")

    with pytest.raises(SystemExit) as exc:
        cli.main(["install", str(path)])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "gitnest does not install system packages" in err
    assert f"sudo apt install {path} && gitnest install --confirm {path}" in err


def test_install_confirm_prints_result(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_confirm(path: str, **kwargs: object) -> InstallInfo:
        called.update({"path": path, **kwargs})
        return InstallInfo(
            source_path=Path(path), destination=tmp_path / "dest", extracted_paths=(), kind="system_package",
            source_removed=True, package_name="app", package_version="1.2.0", package_manager="apt",
        )

    monkeypatch.setattr(cli, "confirm_system_package", fake_confirm)

    cli.main(["install", "--confirm", "--keep-source", "app_1.2.0_amd64.deb"])

    assert called == {
        "path": "app_1.2.0_amd64.deb", "keep_source": True, "untrusted": False,
        "provider": None, "owner": None, "repo": None, "tag": None, "origin": None,
        "sha256": None, "require_digest": None,
    }
    assert capsys.readouterr().err == f"{SUCCESS} Confirmed apt package app 1.2.0 into {tmp_path / 'dest'}\n"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--confirm", "-D", "https://github.com/o/r"], "--confirm cannot be used with -D/--download"),
        (["--confirm", "--pipx", "app.deb"], "--confirm cannot be used with --pipx"),
        (["--confirm", "--asset-name", "x", "app.deb"], "--confirm cannot be used with --asset-name"),
        (["--confirm", "--from", "github/o/r/v1", "app.deb"], "--from requires --untrusted"),
        (["--confirm", "--untrusted", "app.deb"], "--untrusted requires --from"),
        (["--confirm", "--tag", "v1", "app.deb"], "--confirm cannot be used with --tag"),
    ],
)
def test_install_confirm_conflicts(argv, message, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["install", *argv])
    assert exc.value.code == 1
    assert message in capsys.readouterr().err


def test_uninstall_system_package_prints_handoff_and_exits_0(monkeypatch, capsys, tmp_path) -> None:
    command = "sudo apt remove app && gitnest uninstall --confirm github/apple/swift-protobuf --id x"
    info = UninstallInfo(
        name="apple/swift-protobuf", provider="github", owner="apple", repo="swift-protobuf",
        removed=(
            RemovedVersionInfo(
                tag="v1.2.0", install_id="x", destination=tmp_path,
                handoff=HandoffInfo(
                    package_manager="apt", command=command, package_name="app",
                    confirm_command="gitnest uninstall --confirm github/apple/swift-protobuf --id x",
                ),
            ),
        ),
    )
    monkeypatch.setattr(cli, "uninstall", lambda name, **kwargs: info)

    cli.main(["uninstall", "apple/swift-protobuf"])

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"{WARNING} gitnest does not remove system packages. Run:")
    assert command in captured.err


def test_uninstall_confirm_passes_flag(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_uninstall(name: str, **kwargs: object) -> UninstallInfo:
        called.update(kwargs)
        return UninstallInfo(name=name, provider="github", owner="apple", repo="swift-protobuf")

    monkeypatch.setattr(cli, "uninstall", fake_uninstall)

    cli.main(["uninstall", "--confirm", "--id", "x", "apple/swift-protobuf"])

    assert called["confirm"] is True
    assert called["install_id"] == "x"


def test_help_describes_system_package_handoff(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["install", "--help"])
    install_help = " ".join(capsys.readouterr().out.split())
    assert "--confirm" in install_help
    assert "gitnest install -D github/OWNER/REPO/.deb" in install_help
    assert "never runs sudo" in install_help
    with pytest.raises(SystemExit):
        cli.main(["uninstall", "--help"])
    uninstall_help = " ".join(capsys.readouterr().out.split())
    assert "--confirm" in uninstall_help
    assert "'handoff' mapping with package_manager, package_name, command, and confirm_command" in uninstall_help


# --- release targets ------------------------------------------------------------


def test_download_target_passes_tag_and_pattern(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}
    _capture_download(monkeypatch, tmp_path, called)

    cli.main(["download", "github/apple/swift-protobuf/cli/v1.2.0/*musl*.tar.gz"])

    assert called["url"] == "https://github.com/apple/swift-protobuf"
    assert (called["tag"], called["ext"], called["pattern"]) == ("cli/v1.2.0", None, "*musl*.tar.gz")
    assert called["platform"] == Platform("linux", "x86_64", "gnu")


def test_download_extension_selector_acts_as_ext(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}
    _capture_download(monkeypatch, tmp_path, called)

    cli.main(["download", "github/apple/swift-protobuf/.zip"])

    assert (called["tag"], called["ext"], called["pattern"]) == (None, ".zip", None)


@pytest.mark.parametrize("argv", [["--owner", "apple", "--repo", "r"], ["--url", "https://github.com/o/r"]])
def test_download_removed_repository_flags_are_usage_errors(argv, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["download", *argv])
    assert exc.value.code == 2
    assert "TARGET" in capsys.readouterr().err


def test_install_target_without_download_flag_suggests_d(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "install", lambda *args, **kwargs: pytest.fail("install called"))

    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "github/OWNER/REPO"])

    assert exc.value.code == 1
    assert "gitnest install -D github/OWNER/REPO" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["download", "direct/acme/tool/1.2"],
        ["download", "--dry-run", "direct/acme/tool/1.2"],
        ["install", "-D", "direct/acme/tool/1.2"],
        ["install", "-D", "--dry-run", "direct/acme/tool/1.2"],
        ["install", "--update", "-D", "direct/acme/tool/1.2"],
    ],
)
def test_direct_targets_explain_manual_install_without_network(argv, monkeypatch, capsys) -> None:
    def no_network(*args: object, **kwargs: object) -> None:
        pytest.fail("network access")

    monkeypatch.setattr(requests.Session, "request", no_network)

    with pytest.raises(SystemExit) as exc:
        cli.main(argv)

    assert exc.value.code == 1
    err = " ".join(capsys.readouterr().err.split())
    assert "direct apps are downloaded manually" in err
    assert "gitnest install --untrusted --from direct/acme/tool/TAG PATH" in err


def test_install_direct_target_without_download_flag_suggests_untrusted(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "install", lambda *args, **kwargs: pytest.fail("install called"))

    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "direct/acme/tool/1.2"])

    assert exc.value.code == 1
    err = " ".join(capsys.readouterr().err.split())
    assert "gitnest install --untrusted --from direct/acme/tool/1.2 PATH" in err
    assert "-D" not in err


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (
            ["--untrusted", "--from", "direct/acme/tool/1.2", "--origin", "https://sourceforge.net/x", "t.AppImage"],
            {"provider": "direct", "owner": "acme", "repo": "tool", "tag": "1.2", "origin": "https://sourceforge.net/x"},
        ),
        (
            ["--update", "--untrusted", "--from", "direct/acme/tool/1.3", "--origin", "USB stick", "t.AppImage"],
            {"update": True, "new_tag": "1.3", "origin": "USB stick"},
        ),
        (["t.AppImage"], {"origin": None}),
    ],
)
def test_install_command_passes_origin(argv, expected, monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(path: str, **kwargs: object) -> InstallInfo | UpdateInfo:
        called.update(kwargs)
        info = InstallInfo(source_path=Path(path), destination=tmp_path, extracted_paths=(), kind="appimage")
        if kwargs["update"]:
            return UpdateInfo(provider="direct", owner="acme", repo="tool", new_tag="1.3", install=info)
        return info

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(["install", *argv])

    assert {key: called[key] for key in expected} == expected


def test_install_from_nested_target_passes_the_nested_owner(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(path: str, **kwargs: object) -> InstallInfo:
        called.update(kwargs)
        return InstallInfo(source_path=Path(path), destination=tmp_path, extracted_paths=(), kind="appimage")

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(["install", "--untrusted", "--from", "direct/acme/tools/cli/-/1.0", "cli.AppImage"])

    assert {key: called[key] for key in ("provider", "owner", "repo", "tag")} == {
        "provider": "direct",
        "owner": "acme/tools",
        "repo": "cli",
        "tag": "1.0",
    }


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["install", "direct/acme/tools/cli/-/1.0"], "gitnest install --untrusted --from direct/acme/tools/cli/-/1.0 PATH"),
        (["download", "direct/acme/tools/cli/-/1.0"], "gitnest install --untrusted --from direct/acme/tools/cli/-/TAG PATH"),
        (["download", "github/a/b/c/-/v1"], "Provider github does not support nested groups: a/b"),
        (["download", "gitea/a/b/c/-/v1"], "Provider gitea does not support nested groups: a/b"),
        (["install", "--untrusted", "--from", "github/a/b/c/-/v1", "x.zip"], "does not support nested groups"),
    ],
)
def test_nested_targets_on_the_cli(argv, expected, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)

    assert exc.value.code == 1
    assert expected in " ".join(capsys.readouterr().err.split())


def test_install_confirm_passes_origin(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_confirm(path: str, **kwargs: object) -> InstallInfo:
        called.update(kwargs)
        return InstallInfo(
            source_path=Path(path), destination=tmp_path, extracted_paths=(), kind="system_package",
            package_name="app", package_version="1.2.0", package_manager="apt",
        )

    monkeypatch.setattr(cli, "confirm_system_package", fake_confirm)

    cli.main(["install", "--confirm", "--origin", "vendor portal", "app_1.2.0_amd64.deb"])

    assert called["origin"] == "vendor portal"


def test_install_download_rejects_origin(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "install_from_url", lambda *args, **kwargs: pytest.fail("install_from_url called"))

    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "-D", "--origin", "sourceforge", "github/OWNER/REPO"])

    assert exc.value.code == 1
    assert "-D records the downloaded file URL as the origin itself" in capsys.readouterr().err


def test_list_shows_origin_host_and_escapes_text(monkeypatch, capsys, tmp_path) -> None:
    def item(install_id: str, origin: str | None) -> ListItemInfo:
        return ListItemInfo(name="1.2", kind="appimage", path=tmp_path, installed=True, install_id=install_id, origin=origin)

    tag = TagListInfo(
        name="1.2",
        path=tmp_path,
        items=(
            item("a", "https://sourceforge.net/projects/tool/files/tool.AppImage"),
            item("b", "[red]USB stick[/red]"),
            item("c", None),
        ),
    )
    info = AppListInfo(
        app_dir=tmp_path,
        installed_only=True,
        providers=(
            ProviderListInfo(
                name="direct",
                owners=(OwnerListInfo(name="acme", repos=(RepoListInfo(owner="acme", name="tool", tags=(tag,)),)),),
            ),
        ),
    )
    monkeypatch.setattr(cli, "list_apps", lambda *, installed: info)
    monkeypatch.setenv("COLUMNS", "200")

    cli.main(["list", "--installed"])

    out = capsys.readouterr().out
    assert "from=sourceforge.net" in out
    assert "projects/tool" not in out
    assert "from=[red]USB stick[/red]" in out
    assert out.count("from=") == 2


def test_install_help_shows_direct_and_origin(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["install", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "--origin TEXT" in out
    assert "not with -D" in out
    assert "gitnest install --untrusted --from direct/PUBLISHER/APP/VERSION --origin URL ./app.AppImage" in out
    assert "updates never keep the old origin" in out


def test_download_help_explains_direct(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["download", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "direct (apps without a supported forge) has no downloads" in out


def test_install_existing_local_path_named_like_a_target_installs(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    local = tmp_path / "github" / "o" / "r.zip"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"zip")
    called: dict[str, object] = {}

    def fake_install(path: str, **kwargs: object) -> InstallInfo:
        called["path"] = path
        return InstallInfo(source_path=Path(path), destination=tmp_path, extracted_paths=(), kind="archive")

    monkeypatch.setattr(cli, "install", fake_install)

    cli.main(["install", "github/o/r.zip"])

    assert called["path"] == "github/o/r.zip"


def test_install_update_download_passes_old_record_tag(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install_from_url(url: str, **kwargs: object) -> DownloadInstallInfo:
        called.update({"url": url, **kwargs})
        return _download_install_info(tmp_path, update=True)

    monkeypatch.setattr(cli, "install_from_url", fake_install_from_url)

    cli.main(["install", "--update", "--tag", "v0.9.0", "-D", "github/apple/swift-protobuf/.AppImage"])

    assert called["url"] == "github/apple/swift-protobuf/.AppImage"
    assert (called["update"], called["tag"]) == (True, "v0.9.0")


def test_download_help_shows_targets(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["download", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "TARGET" in out
    assert "gitnest download github/OWNER/REPO" in out
    assert "'github/OWNER/REPO/v1.0.0/*musl*.tar.gz'" in out
    assert "--owner" not in out and "--url" not in out


def test_install_help_shows_from(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["install", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "--from PROVIDER/OWNER/REPO/TAG" in out
    assert "gitnest install --untrusted --from github/OWNER/REPO/v1.0.0 ./app.AppImage" in out
    assert "gitnest install -D github/OWNER/REPO" in out
    for removed in ("--owner", "--repo", "--new-tag"):
        assert removed not in out


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class _AppDirConf:
    def __init__(self, app_dir: Path) -> None:
        self.app_dir = app_dir

    def get(self, key):
        return self.app_dir if key == "APP_DIR" else None


def _local_zip(monkeypatch, tmp_path: Path) -> Path:
    from gitnest import utils

    monkeypatch.setattr(utils, "CONF", _AppDirConf(tmp_path / "apps"))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    archive = tmp_path / "apps" / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "tool.zip"
    archive.parent.mkdir(parents=True)
    with zipfile.ZipFile(archive, "w") as zip_file:
        zip_file.writestr("tool/bin/tool", "#!/bin/sh\nexit 0\n")
    return archive


def test_yaml_stdout_stays_parseable_when_a_question_is_asked(monkeypatch, capsys, tmp_path) -> None:
    archive = _local_zip(monkeypatch, tmp_path)
    monkeypatch.setattr("sys.stdin", _TTY("1\nrun\n"))

    cli.main(["install", "--yaml", str(archive)])

    captured = capsys.readouterr()
    payload = yaml.safe_load(captured.out)
    assert payload["link_paths"] == [str(tmp_path / "bin" / "run")]
    assert "Select executables for launchers" in captured.err
    assert "Launcher name for bin/tool [swift-protobuf]:" in captured.err


def test_install_reports_launchers_and_shortcuts(monkeypatch, capsys, tmp_path) -> None:
    archive = _local_zip(monkeypatch, tmp_path)
    monkeypatch.setattr("sys.stdin", _TTY("1\n\n"))

    cli.main(["install", str(archive)])

    captured = capsys.readouterr()
    executable = archive.parent / "bin" / "tool"
    shortcut = tmp_path / "home" / ".local" / "share" / "applications" / "gitnest-swift-protobuf.desktop"
    assert captured.out == ""
    assert f"{SUCCESS} Installed tool.zip as archive into {archive.parent}" in captured.err
    assert f"{INFO} Launcher {tmp_path / 'bin' / 'swift-protobuf'} -> {executable}" in captured.err
    assert f"{INFO} Shortcut {shortcut}" in captured.err


def test_install_shows_result_notes(monkeypatch, capsys, tmp_path) -> None:
    info = InstallInfo(
        source_path=tmp_path / "app.AppImage", destination=tmp_path, extracted_paths=(), kind="appimage",
        notes=("AppImage marked executable.",),
    )
    monkeypatch.setattr(cli, "install", lambda *args, **kwargs: info)

    cli.main(["install", str(tmp_path / "app.AppImage")])

    assert f"{INFO} AppImage marked executable." in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["-q", "install"], ["install", "--quiet"]])
def test_quiet_hides_status_but_keeps_handoff(monkeypatch, capsys, tmp_path, argv) -> None:
    monkeypatch.setattr(cli, "install_from_url", lambda url, **kwargs: _download_install_info(tmp_path))
    cli.main([*argv, "-D", "https://github.com/apple/swift-protobuf"])
    assert capsys.readouterr() == ("", "")

    monkeypatch.setattr(cli, "install_from_url", lambda url, **kwargs: _handoff_info(tmp_path))
    cli.main([*argv, "-D", "https://github.com/apple/swift-protobuf"])
    assert "gitnest does not install system packages" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["-v", "install"], ["install", "--verbose"]])
def test_verbose_shows_debug_detail(monkeypatch, capsys, tmp_path, argv) -> None:
    monkeypatch.setattr(cli, "install_from_url", lambda url, **kwargs: _download_install_info(tmp_path))

    cli.main([*argv, "-D", "https://github.com/apple/swift-protobuf"])

    path = tmp_path / "apps" / "apple" / "swift-protobuf" / "v1.0.0" / "tool.tar.gz"
    assert f"Removed source {path}" in capsys.readouterr().err


def test_verbose_shows_requested_urls(monkeypatch, capsys) -> None:
    def fake_get(self, url, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(requests.Session, "get", fake_get)

    with pytest.raises(SystemExit):
        cli.main(["release", "latest", "github/apple/swift-protobuf", "-v"])

    assert "GET https://api.github.com/repos/apple/swift-protobuf/releases/latest" in capsys.readouterr().err


def test_verbose_names_the_token_source_without_the_value(monkeypatch, capsys) -> None:
    sent: list[object] = []

    def fake_get(self, url, **kwargs):
        sent.append(kwargs["auth"].token)
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(requests.Session, "get", fake_get)
    monkeypatch.setenv("GH_TOKEN", "ghp-very-secret")

    with pytest.raises(SystemExit):
        cli.main(["-v", "release", "latest", "github/astral-sh/uv"])

    out, err = capsys.readouterr()
    assert sent == ["ghp-very-secret"]
    assert "Using github token from GH_TOKEN" in err
    assert "ghp-very-secret" not in out + err


@pytest.mark.parametrize("argv", [["-q", "-v", "list"], ["-q", "list", "-v"], ["list", "--quiet", "--verbose"]])
def test_quiet_and_verbose_together_is_a_usage_error(argv, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)

    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "not allowed with argument" in err or "cannot be used together" in err


def test_error_notes_follow_the_error_on_stderr(monkeypatch, capsys, tmp_path) -> None:
    def fail(url, **kwargs):
        error = ValueError("Install target already exists")
        error.add_note(f"Downloaded file kept at {tmp_path / 'tool.zip'}")
        error.add_note("Retry with: gitnest install PATH")
        raise error

    monkeypatch.setattr(cli, "install_from_url", fail)

    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "-D", "github/apple/swift-protobuf"])

    captured = capsys.readouterr()
    assert exc.value.code == 1
    assert captured.out == ""
    lines = captured.err.splitlines()
    assert lines[0].rstrip() == f"{ERROR} Install target already exists"
    assert lines[1].strip() == f"Downloaded file kept at {tmp_path / 'tool.zip'}"
    assert lines[2].strip() == "Retry with: gitnest install PATH"


def test_version_prints_the_installed_version(capsys) -> None:
    cli.main(["--version"])

    captured = capsys.readouterr()
    assert captured.out == f"gitnest {version('gitnest')}\n"
    assert captured.err == ""


@pytest.mark.parametrize("argv", [["--yaml", "--version"], ["--version", "--yaml"]])
def test_yaml_version_reports_the_schema_in_any_flag_order(argv, capsys) -> None:
    cli.main(argv)

    payload = yaml.safe_load(capsys.readouterr().out)
    assert payload == {"version": version("gitnest"), "yaml_schema": YAML_SCHEMA}
    assert isinstance(payload["version"], str)
    assert payload["yaml_schema"] == 2


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def _patch_tui(monkeypatch) -> list[str]:
    import gitnest.tui

    opened: list[str] = []
    monkeypatch.setattr(gitnest.tui, "run", lambda: opened.append("tui"))
    return opened


@pytest.mark.parametrize(
    ("stdin_terminal", "stdout_terminal"),
    [(False, False), (True, False), (False, True)],
)
def test_bare_gitnest_without_a_terminal_is_a_usage_error(capsys, monkeypatch, stdin_terminal, stdout_terminal) -> None:
    opened = _patch_tui(monkeypatch)
    monkeypatch.setattr(cli, "_interactive_terminal", lambda: stdin_terminal and stdout_terminal)

    with pytest.raises(SystemExit) as exc:
        cli.main([])

    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "usage: gitnest" in captured.err
    assert "a command is required" in captured.err
    assert opened == []


def test_interactive_terminal_needs_stdin_and_stdout(monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", _Terminal())
    monkeypatch.setattr("sys.stdout", io.StringIO())
    assert cli._interactive_terminal() is False

    monkeypatch.setattr("sys.stdout", _Terminal())
    assert cli._interactive_terminal() is True

    monkeypatch.setattr("sys.stdin", io.StringIO())
    assert cli._interactive_terminal() is False


def test_bare_gitnest_on_a_terminal_opens_the_ui_and_exits_0(capsys, monkeypatch) -> None:
    opened = _patch_tui(monkeypatch)
    monkeypatch.setattr(cli, "_interactive_terminal", lambda: True)

    cli.main([])

    assert opened == ["tui"]
    assert capsys.readouterr() == ("", "")


def test_yaml_without_a_command_on_a_terminal_is_a_usage_error(capsys, monkeypatch) -> None:
    opened = _patch_tui(monkeypatch)
    monkeypatch.setattr(cli, "_interactive_terminal", lambda: True)

    with pytest.raises(SystemExit) as exc:
        cli.main(["--yaml"])

    assert exc.value.code == 2
    assert opened == []
    assert "a command is required" in capsys.readouterr().err


def test_version_and_commands_on_a_terminal_do_not_open_the_ui(capsys, monkeypatch) -> None:
    opened = _patch_tui(monkeypatch)
    monkeypatch.setattr(cli, "_interactive_terminal", lambda: True)
    monkeypatch.setattr(cli, "list_apps", lambda installed=False: cli.AppListInfo(Path("apps"), installed, ()))

    cli.main(["--version"])
    cli.main(["list", "--yaml"])

    assert opened == []
    out = capsys.readouterr().out
    assert out.startswith("gitnest ")
    assert "providers: []" in out


def test_help_mentions_the_interactive_interface(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"])

    out = " ".join(capsys.readouterr().out.split())
    assert "Run gitnest without a command on an interactive terminal to open the interactive interface" in out


def test_help_lists_version(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"])

    out = " ".join(capsys.readouterr().out.split())
    assert "--version" in out
    assert "yaml_schema" in out


def test_help_describes_output_streams_and_verbosity(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"])

    out = capsys.readouterr().out
    assert "-q, --quiet" in out
    assert "-v, --verbose" in out
    assert "go to stderr" in out


def test_install_help_describes_launcher_name_question(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["install", "--help"])

    out = " ".join(capsys.readouterr().out.split())
    assert "then each launcher name" in out
    assert "-q, --quiet" in out


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["download"], "gitlab/GROUP/SUBGROUP/REPO/-/v1.0.0"),
        (["install"], "direct/GROUP/SUB/APP/-/TAG"),
        (["release"], "gitlab/GROUP/SUB/REPO/-/TAG"),
        (["uninstall"], "SUBGROUP/REPO"),
    ],
)
def test_help_describes_nested_projects(command, expected, capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main([*command, "--help"])

    assert expected in " ".join(capsys.readouterr().out.split())


def test_dry_run_shows_gitlab_link_labels(monkeypatch, capsys) -> None:
    from gitnest.remotes import Gitlab

    asset = AssetInfo(1, "gitlab-runner_x86_64.rpm", None, "https://gitlab.com/x", None, None, None, {}, "package: RPM x86_64")
    release = ReleaseInfo(None, "v19.5.5", None, "https://gitlab.com/r", None, None, "stable", (asset,), {})

    def resolve(self, *args, **kwargs) -> AssetResolution:
        return AssetResolution(release=release, inputs=SelectionInputs(), asset=asset)

    monkeypatch.setattr(Gitlab, "resolve_asset", resolve)

    cli.main(["download", "--dry-run", "https://gitlab.com/gitlab-org/gitlab-runner/-/releases/v19.5.5/downloads/x.rpm"])

    assert "gitlab-runner_x86_64.rpm [package: RPM x86_64]" in capsys.readouterr().out


def test_help_mentions_gitlab(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["config", "--help"])

    out = " ".join(capsys.readouterr().out.split())
    assert "gitlab.token for gitlab.com" in out and "url/api/v4" in out


def test_download_and_install_pass_pre(monkeypatch, tmp_path) -> None:
    seen: list[object] = []

    def resolve(self, *args, **kwargs):
        seen.append(kwargs["prerelease"])
        return AssetResolution(release=_release(), inputs=SelectionInputs(channel="prerelease"), asset=_release().assets[0])

    def fake_resolve_install_url(url, **kwargs):
        seen.append(kwargs["prerelease"])
        return AssetResolution(release=_release(), inputs=SelectionInputs(channel="prerelease"), asset=_release().assets[0])

    monkeypatch.setattr(Github, "resolve_asset", resolve)
    monkeypatch.setattr(cli, "resolve_install_url", fake_resolve_install_url)

    cli.main(["download", "--dry-run", "--pre", "github/apple/swift-protobuf"])
    cli.main(["install", "-D", "--dry-run", "--pre", "github/apple/swift-protobuf"])
    cli.main(["download", "--dry-run", "github/apple/swift-protobuf"])

    assert seen == [True, True, False]


def test_dry_run_prints_the_channel(monkeypatch, capsys) -> None:
    release = _release()
    resolution = AssetResolution(release=release, inputs=SelectionInputs(channel="prerelease"), asset=release.assets[0])
    monkeypatch.setattr(Github, "resolve_asset", lambda self, *args, **kwargs: resolution)

    cli.main(["download", "--dry-run", "--pre", "github/apple/swift-protobuf"])

    assert "Channel: prerelease" in capsys.readouterr().out


def test_install_pre_requires_download(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "--pre", "./app.zip"])
    assert exc.value.code == 1
    assert "--pre requires -D/--download" in capsys.readouterr().err


def test_release_latest_pre(monkeypatch, capsys) -> None:
    seen: list[bool] = []

    def release_for(self, tag, prerelease=False):
        seen.append(prerelease)
        return _release()

    monkeypatch.setattr(Github, "_release_for", release_for)

    cli.main(["release", "latest", "--pre", "github/apple/swift-protobuf"])
    cli.main(["release", "latest", "github/apple/swift-protobuf"])

    assert seen == [True, False]
    assert capsys.readouterr().out.count("v1.0.0 stable") == 2


def test_help_describes_channels(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["install", "--help"])

    out = " ".join(capsys.readouterr().out.split())
    assert "--pre" in out and "uninstall" in out and "without --pre" in out


# --- installed versions -----------------------------------------------------------


def _switch_info(tmp_path: Path, *, previous: str | None = "v1.0.0", notes: tuple[str, ...] = ()) -> SwitchInfo:
    return SwitchInfo(
        provider="github", owner="apple", repo="swift-protobuf", tag="v2.0.0", install_id="new",
        previous_tag=previous, previous_install_id="old" if previous else None,
        link_paths=(tmp_path / "bin" / "tool",), shortcut_paths=(tmp_path / "tool.desktop",), notes=notes,
    )


def test_switch_command_passes_options_and_reports_the_active_version(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_switch(name: str, tag: str, **kwargs: object) -> SwitchInfo:
        called.update({"name": name, "tag": tag, **kwargs})
        return _switch_info(tmp_path)

    monkeypatch.setattr(cli, "switch", fake_switch)

    cli.main(["switch", "--id", "new", "-l", "tool:bin/tool", "swift-protobuf", "v2.0.0"])

    assert called == {
        "name": "swift-protobuf", "tag": "v2.0.0", "install_id": "new", "links": (("tool", "bin/tool"),),
        "choose_links": None, "icon": None,
    }
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"{SUCCESS} github/apple/swift-protobuf v2.0.0 is now active (was v1.0.0)\n")
    assert f"{INFO} Launcher {tmp_path / 'bin' / 'tool'}\n" in captured.err


def test_switch_command_asks_for_launchers_only_on_a_terminal(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}
    monkeypatch.setattr(cli, "switch", lambda name, tag, **kwargs: called.update(kwargs) or _switch_info(tmp_path))
    monkeypatch.setattr("sys.stdin", _TTY(""))

    cli.main(["switch", "swift-protobuf", "v2.0.0"])

    assert called["choose_links"] is cli.ask_launchers
    assert called["links"] is None


def test_switch_command_passes_name_only_links(monkeypatch, tmp_path) -> None:
    called: dict[str, object] = {}
    monkeypatch.setattr(cli, "switch", lambda name, tag, **kwargs: called.update(kwargs) or _switch_info(tmp_path))

    cli.main(["switch", "joplin", "v3.7.24", "-l", "joplin"])

    assert called["links"] == (("joplin", None),)


def test_switch_command_prints_yaml(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setattr(cli, "switch", lambda name, tag, **kwargs: _switch_info(tmp_path))

    cli.main(["switch", "--yaml", "swift-protobuf", "v2.0.0"])

    assert yaml.safe_load(capsys.readouterr().out) == {
        "provider": "github", "owner": "apple", "repo": "swift-protobuf", "tag": "v2.0.0", "install_id": "new",
        "previous_tag": "v1.0.0", "previous_install_id": "old", "link_paths": [str(tmp_path / "bin" / "tool")],
        "shortcut_paths": [str(tmp_path / "tool.desktop")], "notes": [], "icon_path": None, "icon_source": None,
    }


def test_switch_to_the_active_version_says_so(monkeypatch, capsys, tmp_path) -> None:
    info = _switch_info(tmp_path, previous=None, notes=("github/apple/swift-protobuf v2.0.0 is already active.",))
    monkeypatch.setattr(cli, "switch", lambda name, tag, **kwargs: info)

    cli.main(["switch", "swift-protobuf", "v2.0.0"])

    assert capsys.readouterr().err == f"{INFO} github/apple/swift-protobuf v2.0.0 is already active\n"


def test_switch_command_failure_exits_1(monkeypatch, capsys) -> None:
    def fail(name: str, tag: str, **kwargs: object) -> SwitchInfo:
        raise ValueError("github/apple/swift-protobuf v2.0.0 has no bin/tool, which launcher tool runs")

    monkeypatch.setattr(cli, "switch", fail)

    with pytest.raises(SystemExit) as exc:
        cli.main(["switch", "--yaml", "swift-protobuf", "v2.0.0"])

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "has no bin/tool" in captured.err


def _two_versions(monkeypatch, tmp_path: Path) -> Path:
    """Install v1.0.0 (active) and v2.0.0 of github/apple/swift-protobuf for real under tmp_path."""
    from gitnest import utils

    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf({"APP_DIR": str(app_dir)}))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    for tag in ("v1.0.0", "v2.0.0"):
        archive = app_dir / "github" / "apple" / "swift-protobuf" / tag / "tool.zip"
        archive.parent.mkdir(parents=True)
        with zipfile.ZipFile(archive, "w") as handle:
            handle.writestr("tool/bin/tool", "#!/bin/sh\n")
        links = ["-l", "tool:bin/tool"] if tag == "v1.0.0" else []
        cli.main(["install", "-q", *links, str(archive)])
    return app_dir


def _installed_tags(app_dir: Path) -> list[str]:
    repos = yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"]
    return [record["tag"] for repo in repos.values() for record in repo["installs"]]


def test_uninstall_of_several_versions_without_a_terminal_needs_yes(monkeypatch, capsys, tmp_path) -> None:
    app_dir = _two_versions(monkeypatch, tmp_path)
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc:
        cli.main(["uninstall", "--yaml", "swift-protobuf"])

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Pass -y/--yes" in captured.err
    assert _installed_tags(app_dir) == ["v1.0.0", "v2.0.0"]

    cli.main(["uninstall", "-y", "--yaml", "swift-protobuf"])

    payload = yaml.safe_load(capsys.readouterr().out)
    assert [item["tag"] for item in payload["removed"]] == ["v2.0.0", "v1.0.0"]
    assert payload["promoted"] is None


def test_uninstall_of_several_versions_asks_on_a_terminal(monkeypatch, capsys, tmp_path) -> None:
    app_dir = _two_versions(monkeypatch, tmp_path)
    monkeypatch.setattr("sys.stdin", _TTY("n\n"))

    with pytest.raises(SystemExit) as exc:
        cli.main(["uninstall", "swift-protobuf"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "github/apple/swift-protobuf v1.0.0" in err and "active" in err
    assert "github/apple/swift-protobuf v2.0.0" in err
    assert "Uninstall these 2 versions? [y/N]" in err
    assert "Uninstall cancelled; nothing was removed" in err
    assert _installed_tags(app_dir) == ["v1.0.0", "v2.0.0"]

    monkeypatch.setattr("sys.stdin", _TTY("y\n"))
    cli.main(["uninstall", "swift-protobuf"])

    assert "github/apple/swift-protobuf" not in yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"]


def test_uninstall_of_the_active_version_reports_the_promotion(monkeypatch, capsys, tmp_path) -> None:
    app_dir = _two_versions(monkeypatch, tmp_path)
    capsys.readouterr()

    cli.main(["uninstall", "--tag", "v1.0.0", "swift-protobuf"])

    err = capsys.readouterr().err
    assert f"{SUCCESS} Uninstalled github/apple/swift-protobuf v1.0.0 (id " in err
    assert f"{SUCCESS} github/apple/swift-protobuf v2.0.0 is now active\n" in err
    assert (tmp_path / "bin" / "tool").resolve() == app_dir / "github" / "apple" / "swift-protobuf" / "v2.0.0" / "bin" / "tool"


def test_list_marks_the_active_version_and_warns_about_interrupted_switches(monkeypatch, capsys, tmp_path) -> None:
    item = ListItemInfo(name="v1.0.0", kind="archive", path=tmp_path, installed=True, install_id="x", active=True)
    tags = (TagListInfo(name="v1.0.0", path=tmp_path, items=(item,)),)
    info = AppListInfo(
        app_dir=tmp_path,
        installed_only=True,
        providers=(
            ProviderListInfo(
                name="github",
                owners=(OwnerListInfo(name="apple", repos=(RepoListInfo(owner="apple", name="swift-protobuf", tags=tags),)),),
            ),
        ),
        notes=("Launchers of github/apple/swift-protobuf run v2.0.0 ... Run gitnest switch github/apple/swift-protobuf v2.0.0",),
    )
    monkeypatch.setattr(cli, "list_apps", lambda *, installed: info)

    cli.main(["list", "--installed"])

    captured = capsys.readouterr()
    assert "v1.0.0  archive  active  id=x" in captured.out
    assert captured.err.startswith(f"{WARNING} Launchers of github/apple/swift-protobuf run v2.0.0")


def test_console_script_runs_main() -> None:
    from importlib.metadata import distribution

    scripts = {ep.name: ep.value for ep in distribution("gitnest").entry_points if ep.group == "console_scripts"}

    assert scripts == {"gitnest": "gitnest.__main__:main"}


@pytest.mark.parametrize("command", ["install", "download"])
def test_help_describes_bare_executables(command, capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main([command, "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "or executable (a bare executable without an extension, Linux and macOS)" in out
    if command == "install":
        assert "gitnest install -D github/asciinema/asciinema --link asciinema" in out
        assert "get launchers but no user-menu shortcuts" in out
        assert "--ignore-platform skips only the architecture part" in out
    else:
        assert "gitnest download --ext executable github/asciinema/asciinema" in out
        assert "lose ties to them" in out


def test_switch_help_describes_bare_executables(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["switch", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "AppImages, bare executables, and standalone .exe files can switch" in out
    assert "switching to one removes the app's shortcuts" in out


# --- SHA-256 verification --------------------------------------------------------------




@pytest.mark.parametrize(
    "argv",
    [
        ["download", "--sha256", "1234", "github/apple/swift-protobuf"],
        ["install", "-D", "--sha256", "zz" * 32, "github/apple/swift-protobuf"],
        ["install", "--sha256", "sha512:" + "a" * 64, "app.tar.gz"],
        ["install", "--confirm", "--sha256", "1234", "app_1.2.0_amd64.deb"],
    ],
)
@responses.activate
def test_malformed_sha256_is_a_usage_error_before_any_request(argv, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)

    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "argument --sha256: Invalid SHA-256 digest" in err
    assert "64 hexadecimal characters, optionally prefixed with sha256:" in err
    assert len(responses.calls) == 0


def test_digest_options_are_passed_and_require_digest_needs_no_download_flag(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(path, **kwargs):
        called.update(kwargs)
        return InstallInfo(source_path=Path(path), destination=tmp_path, extracted_paths=(), kind="archive")

    monkeypatch.setattr(cli, "install", fake_install)
    digest = "AB" * 32

    cli.main(["install", "--require-digest", "--sha256", f"sha256:{digest}", "app.tar.gz"])

    assert (called["sha256"], called["require_digest"]) == (digest.lower(), True)
    cli.main(["install", "app.tar.gz"])
    assert (called["sha256"], called["require_digest"]) == (None, None)  # None reads REQUIRE_DIGEST


def test_download_and_install_help_describe_verification(capsys) -> None:
    for command in ("download", "install"):
        with pytest.raises(SystemExit):
            cli.main([command, "--help"])
        out = capsys.readouterr().out
        assert "--sha256 HEX" in out and "--require-digest" in out
        assert "June 2025" in out and "SHA256SUMS" in out and "REQUIRE_DIGEST" in out


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            DigestRequiredError("tool.tar.gz"),
            "No SHA-256 digest is available for tool.tar.gz",
        ),
        (
            DigestConflictError("tool.tar.gz", [("SHA256SUMS", "a" * 64), ("checksums.txt", "b" * 64)]),
            f"Checksum files disagree about tool.tar.gz (SHA256SUMS: {'a' * 64}, checksums.txt: {'b' * 64})",
        ),
        (
            DigestMismatchError("tool.tar.gz", ExpectedDigest("a" * 64, "forge"), "b" * 64),
            f"SHA-256 mismatch for tool.tar.gz: expected {'a' * 64} (forge), got {'b' * 64}",
        ),
    ],
)
def test_verification_failures_exit_1_with_empty_stdout(monkeypatch, capsys, error, message) -> None:
    def failing(*args, **kwargs):
        raise error

    monkeypatch.setattr(cli, "install_from_url", failing)

    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "-D", "--yaml", "github/apple/swift-protobuf"])

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"{ERROR} {message}" in captured.err


@responses.activate
def test_download_reports_the_verification(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setattr("gitnest.remotes.CONF", _Conf({"APP_DIR": str(tmp_path)}))
    api = "https://api.github.com/repos/apple/swift-protobuf"
    asset = {
        "id": 1, "name": "tool.tar.gz", "size": 4, "browser_download_url": "https://example.test/tool.tar.gz",
        "url": f"{api}/releases/assets/1", "content_type": None, "created_at": None, "updated_at": None,
        "digest": f"sha256:{hashlib.sha256(b'data').hexdigest()}",
    }
    release = {
        "id": 1, "tag_name": "v1.0.0", "name": None, "html_url": "https://github.com/apple/swift-protobuf/releases/v1.0.0",
        "created_at": None, "published_at": None, "draft": False, "prerelease": False, "assets": [asset],
    }
    responses.get(f"{api}/releases/tags/v1.0.0", json=release)
    responses.get(f"{api}/releases/assets/1", body=b"data")

    cli.main(["download", "--yaml", "https://github.com/apple/swift-protobuf/releases/download/v1.0.0/tool.tar.gz"])

    captured = capsys.readouterr()
    document = yaml.safe_load(captured.out)
    assert document["verification"] == {
        "status": "verified", "source": "forge", "checksum_file": None, "sha256": hashlib.sha256(b"data").hexdigest(),
    }
    assert document["asset"]["digest"] == hashlib.sha256(b"data").hexdigest()
    assert f"{SUCCESS} Verified tool.tar.gz (forge)" in captured.err


def test_dry_run_reports_the_digest_line(monkeypatch, capsys) -> None:
    monkeypatch.setattr(Github, "resolve_asset", lambda self, *args, **kwargs: _resolution())

    cli.main(["download", "--dry-run", "--sha256", "c" * 64, "github/apple/swift-protobuf"])

    assert f"Digest: {'c' * 64} (user)" in capsys.readouterr().out
    cli.main(["download", "--dry-run", "--yaml", "--require-digest", "github/apple/swift-protobuf"])
    assert yaml.safe_load(capsys.readouterr().out)["digest"] == {
        "source": None, "checksum_file": None, "expected": None, "required": True, "blocked": True,
    }


def test_list_shows_the_verification_of_installed_versions(monkeypatch, capsys, tmp_path) -> None:
    def item(install_id: str, verification: Verification | None) -> ListItemInfo:
        return ListItemInfo(
            name="1.2", kind="archive", path=tmp_path, installed=True, install_id=install_id, verification=verification
        )

    tag = TagListInfo(
        name="1.2",
        path=tmp_path,
        items=(
            item("a", Verification("verified", "checksum-file", "SHA256SUMS", "a" * 64)),
            item("b", Verification("unverified", sha256="b" * 64)),
            item("c", Verification("unknown")),
        ),
    )
    repos = (RepoListInfo(owner="acme", name="tool", tags=(tag,)),)
    info = AppListInfo(
        app_dir=tmp_path,
        installed_only=True,
        providers=(ProviderListInfo(name="github", owners=(OwnerListInfo(name="acme", repos=repos),)),),
    )
    monkeypatch.setattr(cli, "list_apps", lambda *, installed: info)
    monkeypatch.setenv("COLUMNS", "200")

    cli.main(["list", "--installed"])

    out = capsys.readouterr().out
    assert "digest=verified(checksum-file)" in out
    assert "digest=unverified" in out
    assert "digest=unknown" in out
