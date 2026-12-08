"""Read-only GitHub commands: tag, release, and track."""

from __future__ import annotations

import csv
import re
from pathlib import Path

from conftest import (
    FRIDA_TAG,
    FRIDA_TAG_SHA,
    GITHUB_TOKEN,
    gitnest,
    gitnest_yaml,
    write_conf,
)

FRIDA = "github/frida/frida"
VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def test_tag_get_returns_the_tag_commit() -> None:
    tags = gitnest_yaml("tag", "get", f"{FRIDA}/{FRIDA_TAG}")
    assert [(tag["name"], tag["sha"]) for tag in tags] == [(FRIDA_TAG, FRIDA_TAG_SHA)]


def test_tag_latest_and_list_follow_upstream() -> None:
    latest = gitnest("tag", "latest", FRIDA).stdout.split()
    assert VERSION.match(latest[0])
    listed = gitnest("tag", "list", FRIDA).stdout.splitlines()
    assert len(listed) > 10
    assert all(VERSION.match(line.split()[0]) for line in listed)


def test_release_get_lists_every_asset() -> None:
    [release] = gitnest_yaml("release", "get", f"{FRIDA}/{FRIDA_TAG}")
    assert release["tag_name"] == FRIDA_TAG
    assert release["classification"] == "stable"
    names = {asset["name"] for asset in release["assets"]}
    assert len(names) > 200
    assert f"frida-server-{FRIDA_TAG}-linux-x86_64.xz" in names
    assert f"frida-v{FRIDA_TAG}-napi-v8-linux-x64.tar.gz" in names


def test_github_token_variable_without_config() -> None:
    write_conf(token=False)
    try:
        result = gitnest("-v", "tag", "get", f"{FRIDA}/{FRIDA_TAG}", env={"GITHUB_TOKEN": GITHUB_TOKEN})
    finally:
        write_conf()
    assert FRIDA_TAG_SHA in result.stdout
    assert "Using github token from GITHUB_TOKEN" in result.stderr
    assert GITHUB_TOKEN not in result.output


def test_release_latest_from_url_is_stable() -> None:
    line = gitnest("release", "latest", "https://github.com/frida/frida/releases/latest").stdout
    tag, classification = line.split()[:2]
    assert VERSION.match(tag)
    assert classification == "stable"


def test_release_list_classifies_releases() -> None:
    lines = gitnest("release", "list", FRIDA).stdout.splitlines()
    assert len(lines) > 10
    assert {line.split()[1] for line in lines} <= {"stable", "prerelease", "draft"}


def test_unknown_release_tag_fails() -> None:
    result = gitnest("release", "get", f"{FRIDA}/does-not-exist", expect=1)
    assert "Not found on github: https://api.github.com/repos/frida/frida/releases/tags/does-not-exist" in result.stderr
    assert "tags match exactly" in result.stderr


def test_track_commit_writes_csv(tmp_path: Path) -> None:
    output = tmp_path / "commits.csv"
    result = gitnest("track", "--repo", FRIDA, FRIDA_TAG_SHA, "--output", output)
    assert FRIDA_TAG_SHA in result.stdout
    rows = list(csv.DictReader(output.open()))
    assert [row["sha"] for row in rows] == [FRIDA_TAG_SHA]
    assert rows[0]["message"]
    assert rows[0]["date"].startswith("2026-")


def test_track_commit_url() -> None:
    commits = gitnest_yaml("track", f"https://github.com/frida/frida/commit/{FRIDA_TAG_SHA}")
    assert [commit["sha"] for commit in commits] == [FRIDA_TAG_SHA]
