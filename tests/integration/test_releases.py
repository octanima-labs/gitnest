"""Read-only GitHub commands: tag, release, and track."""

from __future__ import annotations

import csv
import re
from pathlib import Path

from conftest import FRIDA_TAG, FRIDA_TAG_SHA, gtr, gtr_yaml

FRIDA_ARGS = ("--owner", "frida", "--repo", "frida")
VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def test_tag_get_returns_the_tag_commit() -> None:
    tags = gtr_yaml("tag", "get", FRIDA_TAG, *FRIDA_ARGS)
    assert [(tag["name"], tag["sha"]) for tag in tags] == [(FRIDA_TAG, FRIDA_TAG_SHA)]


def test_tag_latest_and_list_follow_upstream() -> None:
    latest = gtr("tag", "latest", *FRIDA_ARGS).stdout.split()
    assert VERSION.match(latest[0])
    listed = gtr("tag", "list", *FRIDA_ARGS).stdout.splitlines()
    assert len(listed) > 10
    assert all(VERSION.match(line.split()[0]) for line in listed)


def test_release_get_lists_every_asset() -> None:
    [release] = gtr_yaml("release", "get", FRIDA_TAG, *FRIDA_ARGS)
    assert release["tag_name"] == FRIDA_TAG
    assert release["classification"] == "stable"
    names = {asset["name"] for asset in release["assets"]}
    assert len(names) > 200
    assert f"frida-server-{FRIDA_TAG}-linux-x86_64.xz" in names
    assert f"frida-v{FRIDA_TAG}-napi-v8-linux-x64.tar.gz" in names


def test_release_latest_from_url_is_stable() -> None:
    line = gtr("release", "latest", "--url", "https://github.com/frida/frida/releases/latest").stdout
    tag, classification = line.split()[:2]
    assert VERSION.match(tag)
    assert classification == "stable"


def test_release_list_classifies_releases() -> None:
    lines = gtr("release", "list", *FRIDA_ARGS).stdout.splitlines()
    assert len(lines) > 10
    assert {line.split()[1] for line in lines} <= {"stable", "prerelease", "draft"}


def test_unknown_release_tag_fails() -> None:
    result = gtr("release", "get", "does-not-exist", *FRIDA_ARGS, expect=1)
    assert "Not found on GitHub: https://api.github.com/repos/frida/frida/releases/tags/does-not-exist" in result.stderr
    assert "tags match exactly" in result.stderr


def test_track_commit_writes_csv(tmp_path: Path) -> None:
    output = tmp_path / "commits.csv"
    result = gtr("track", *FRIDA_ARGS, FRIDA_TAG_SHA, "--output", output)
    assert FRIDA_TAG_SHA in result.stdout
    rows = list(csv.DictReader(output.open()))
    assert [row["sha"] for row in rows] == [FRIDA_TAG_SHA]
    assert rows[0]["message"]
    assert rows[0]["date"].startswith("2026-")


def test_track_commit_url() -> None:
    commits = gtr_yaml("track", f"https://github.com/frida/frida/commit/{FRIDA_TAG_SHA}")
    assert [commit["sha"] for commit in commits] == [FRIDA_TAG_SHA]
