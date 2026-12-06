"""GitLab: lookups, selection from release links, install, source archives, and uninstall (glab)."""

from __future__ import annotations

import pytest
from conftest import (
    BIN_DIR,
    GLAB,
    GLAB_TAG,
    GLAB_TAG_SHA,
    dry_run,
    gitnest,
    gitnest_yaml,
    records,
    run,
    tag_dir,
)

WEB = "https://gitlab.com/gitlab-org/cli"
ASSET = "glab_1.135.0_linux_amd64.tar.gz"


def test_release_get_lists_link_assets() -> None:
    [release] = gitnest_yaml("release", "get", f"{GLAB}/{GLAB_TAG}")
    assert (release["tag_name"], release["classification"], release["id"]) == (GLAB_TAG, "stable", None)
    names = {asset["name"] for asset in release["assets"]}
    assert {ASSET, "glab_1.135.0_linux_amd64.deb", "checksums.txt"} <= names


def test_tag_get_and_commit_url() -> None:
    [tag] = gitnest_yaml("tag", "get", f"{WEB}/-/tags/{GLAB_TAG}")
    assert (tag["name"], tag["sha"]) == (GLAB_TAG, GLAB_TAG_SHA)
    [commit] = gitnest_yaml("track", f"{WEB}/-/commit/{GLAB_TAG_SHA}")
    assert commit["sha"] == GLAB_TAG_SHA


def test_dry_run_selects_the_linux_archive() -> None:
    report = dry_run(f"{GLAB}/{GLAB_TAG}")
    assert (report["result"], report["selected"]) == ("selected", ASSET)


def test_unknown_tag_names_gitlab() -> None:
    result = gitnest("release", "get", f"{GLAB}/does-not-exist", expect=1)
    assert "Not found on gitlab" in result.stderr
    assert "Private projects need gitlab.token" in result.stderr


@pytest.mark.incremental
class TestGlabLifecycle:
    def test_install_from_release_url(self) -> None:
        info = gitnest_yaml("install", "-D", "-l", "glab:bin/glab", f"{WEB}/-/releases/{GLAB_TAG}")
        assert info["download"]["filename"] == ASSET
        assert "1.135.0" in run(BIN_DIR / "glab", "--version").stdout
        [record] = records(GLAB)
        assert record["origin"] == f"{WEB}/-/releases/{GLAB_TAG}/downloads/{ASSET}"
        assert record["owner"] == "gitlab-org"

    def test_source_archive_fallback(self) -> None:
        info = gitnest_yaml("download", f"{GLAB}/{GLAB_TAG}/.tar.bz2")
        assert info["filename"] == f"cli-{GLAB_TAG}.tar.bz2"
        assert (tag_dir(GLAB, GLAB_TAG) / f"cli-{GLAB_TAG}.tar.bz2").stat().st_size > 0

    def test_uninstall(self) -> None:
        gitnest("uninstall", "gitlab-org/cli")
        assert not (BIN_DIR / "glab").exists()
        assert records(GLAB) == []


def test_latest_follows_the_stable_channel() -> None:
    [release] = gitnest_yaml("release", "latest", GLAB)
    assert release["classification"] == "stable"
    assert dry_run(GLAB)["channel"] == "stable"
    assert dry_run("--pre", GLAB)["channel"] == "prerelease"
