from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from gtr import __main__ as cli
from gtr.remotes import AssetInfo, CommitInfo, DownloadInfo, Github, ReleaseInfo, TagInfo
from gtr.utils import InstallInfo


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


def test_track_with_owner_repo_prints_human_and_writes_csv(monkeypatch, capsys, tmp_path) -> None:
    def track_commit(self: Github, *commit_ids: str) -> list[CommitInfo]:
        assert commit_ids == ("abc123",)
        return [CommitInfo("abc123", "Add feature", "2026-07-04T00:00:00Z")]

    output = tmp_path / "commits.csv"
    monkeypatch.setattr(Github, "track_commit", track_commit)

    cli.main(["track", "--owner", "apple", "--repo", "swift-protobuf", "--output", str(output), "abc123"])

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


def test_track_requires_owner_and_repo_together() -> None:
    with pytest.raises(ValueError, match="--owner and --repo"):
        cli.main(["track", "--owner", "apple", "abc123"])


def test_tag_latest_yaml_output(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        Github,
        "get_latest_tag",
        lambda self: TagInfo("v1.0.0", "abc123", "https://example.test/commit", {"ignored": True}),
    )

    cli.main(["tag", "--yaml", "latest", "--owner", "apple", "--repo", "swift-protobuf"])

    assert yaml.safe_load(capsys.readouterr().out) == [
        {"name": "v1.0.0", "sha": "abc123", "url": "https://example.test/commit"}
    ]


def test_release_list_prints_human(monkeypatch, capsys) -> None:
    monkeypatch.setattr(Github, "list_releases", lambda self: [_release()])

    cli.main(["release", "list", "--owner", "apple", "--repo", "swift-protobuf"])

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
    monkeypatch.setattr(Github, "download_asset", lambda self, tag, ext: download)

    cli.main(["download", "--owner", "apple", "--repo", "swift-protobuf", "--ext", ".tar.gz"])

    assert capsys.readouterr().out == f"Downloaded tool.tar.gz to {tmp_path / 'tool.tar.gz'}\n"


def test_install_command_uses_keep_source(monkeypatch, capsys, tmp_path) -> None:
    called: dict[str, object] = {}

    def fake_install(path: str, *, keep_source: bool) -> InstallInfo:
        called["path"] = path
        called["keep_source"] = keep_source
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

    assert called == {"path": "tool.zip", "keep_source": True}
    assert capsys.readouterr().out == (
        f"Installed tool.zip as archive into {tmp_path / 'apps'} source_removed=False\n"
    )
