"""Frida: downloads, unsupported formats, foreign-platform installs, and source archive lifecycles.

Frida ships ~250 assets per release, mostly .xz/.tar.xz (unsupported for installation).
On Linux, its only installable assets are the napi .tar.gz prebuilds and the source archives.
Each class uses its own tag directory so uninstalls never touch another scenario's files.
"""

from __future__ import annotations

import os
import re
from typing import Any, ClassVar

import pytest
from conftest import FRIDA, FRIDA_TAG, gitnest, gitnest_yaml, records, tag_dir

URL = "https://github.com/frida/frida"
PORTAL = f"frida-portal-{FRIDA_TAG}-linux-x86_64.xz"
PORTAL_MUSL = f"frida-portal-{FRIDA_TAG}-linux-x86_64-musl.xz"


def _tags(listing: dict[str, Any], provider: str, owner: str, repo: str) -> dict[str, Any]:
    for prov in listing["providers"]:
        if prov["name"] != provider:
            continue
        for own in prov["owners"]:
            if own["name"] != owner:
                continue
            for rep in own["repos"]:
                if rep["name"] == repo:
                    return {tag["name"]: tag for tag in rep["tags"]}
    return {}


@pytest.mark.incremental
class TestDownloads:
    def test_pattern_download(self) -> None:
        info = gitnest_yaml("download", f"{FRIDA}/{FRIDA_TAG}/frida-portal-*.xz")
        path = tag_dir(FRIDA, FRIDA_TAG) / PORTAL
        assert info["path"] == str(path)
        assert info["reused"] is False
        assert info["selection"]["pattern"] == "frida-portal-*.xz"
        assert path.stat().st_size == info["asset"]["size"]

    def test_existing_destination_is_an_error(self) -> None:
        result = gitnest("download", f"{FRIDA}/{FRIDA_TAG}/frida-portal-*.xz", expect=1)
        path = tag_dir(FRIDA, FRIDA_TAG) / PORTAL
        assert f"Download destination already exists: {path}. Install it with gitnest install {path}" in result.stderr

    def test_exact_asset_url_download(self) -> None:
        info = gitnest_yaml("download", f"{URL}/releases/download/{FRIDA_TAG}/{PORTAL_MUSL}")
        assert info["source"] == "asset"
        assert info["filename"] == PORTAL_MUSL
        assert (tag_dir(FRIDA, FRIDA_TAG) / PORTAL_MUSL).is_file()

    def test_unsupported_local_install_fails(self) -> None:
        path = tag_dir(FRIDA, FRIDA_TAG) / PORTAL
        result = gitnest("install", path, expect=1)
        assert f"Unsupported install archive: {PORTAL}" in result.stderr
        assert path.is_file()
        assert records(FRIDA) == []

    def test_unsupported_download_install_keeps_the_file(self) -> None:
        result = gitnest("install", "-D", f"{FRIDA}/{FRIDA_TAG}/frida-portal-*-musl.xz", expect=1)
        path = tag_dir(FRIDA, FRIDA_TAG) / PORTAL_MUSL
        assert f"Downloaded file kept at {path}" in result.stderr
        assert f"Retry with: gitnest install {path}" in result.stderr
        assert path.is_file()

    def test_list_shows_downloads(self) -> None:
        tags = _tags(gitnest_yaml("list"), "github", "frida", "frida")
        [item] = tags[FRIDA_TAG]["items"]
        assert item["installed"] is False
        assert item["content_counts"] == {"file": 2}
        assert "frida" in gitnest("list").stdout


@pytest.mark.incremental
class TestForeignPlatforms:
    """Windows assets download fine; installing them on Linux needs --ignore-platform."""

    tag = "17.28.1"
    exe = f"frida-gum-devkit-{tag}-windows-x86_64.exe"

    def test_download_windows_executable(self) -> None:
        info = gitnest_yaml("download", "--os", "windows", "--asset-name", "gum-devkit", f"{FRIDA}/{self.tag}")
        assert info["filename"] == self.exe
        assert info["selection"]["os"] == "windows"
        assert info["selection"]["filters"] == ["gum-devkit"]

    def test_windows_executable_is_refused_on_linux(self) -> None:
        result = gitnest("install", tag_dir(FRIDA, self.tag) / self.exe, expect=1)
        assert f"{self.exe} is built for windows, not for this machine (linux/x86_64 (gnu))" in result.stderr
        assert "--ignore-platform" in result.stderr
        assert (tag_dir(FRIDA, self.tag) / self.exe).is_file()
        assert records(FRIDA) == []

    def test_ignore_platform_installs_it(self) -> None:
        info = gitnest_yaml("install", "--ignore-platform", tag_dir(FRIDA, self.tag) / self.exe)
        assert info["kind"] == "windows_executable"
        assert info["notes"] == ["Windows executable classified only."]
        assert info["link_paths"] == []
        [record] = records(FRIDA)
        assert (record["tag"], record["kind"]) == (self.tag, "windows_executable")

    def test_uninstall(self) -> None:
        info = gitnest_yaml("uninstall", FRIDA, "--tag", self.tag)
        assert info["removed"][0]["metadata_removed"] is True
        assert not tag_dir(FRIDA, self.tag).exists()
        assert records(FRIDA) == []


@pytest.mark.incremental
class TestSourceArchiveLifecycle:
    old, new = "17.28.0", "17.29.0"
    url: ClassVar[str] = f"{URL}/archive/refs/tags"

    def test_install_source_zip(self) -> None:
        info = gitnest_yaml("install", "-D", f"{FRIDA}/{self.old}/.zip")
        assert info["download"]["source"] == "archive"
        assert info["install"]["kind"] == "archive"
        assert info["install"]["link_paths"] == []  # non-interactive installs skip links
        destination = tag_dir(FRIDA, self.old)
        assert (destination / "README.md").is_file()
        assert not (destination / f"{self.old}.zip").exists()
        [record] = records(FRIDA)
        assert record["origin"] == f"{self.url}/{self.old}.zip"
        assert record["selection"]["ext"] == ".zip"

    def test_extraction_keeps_executable_bits(self) -> None:
        assert os.access(tag_dir(FRIDA, self.old) / "configure", os.X_OK)

    def test_update_dry_run_keeps_the_installed_kind(self) -> None:
        report = gitnest_yaml("install", "--update", "--dry-run", "-D", f"{FRIDA}/{self.new}")
        assert report["result"] == "source_archive"
        assert report["source_url"] == f"{self.url}/{self.new}.zip"

    def test_update(self) -> None:
        info = gitnest_yaml("install", "--update", "-D", f"{FRIDA}/{self.new}")
        # Without launchers no version is active, so nothing switches; the old version stays.
        assert (info["update"]["new_tag"], info["update"]["switch"], info["update"]["removed"]) == (self.new, None, [])
        assert (tag_dir(FRIDA, self.old) / "README.md").is_file()
        assert (tag_dir(FRIDA, self.new) / "README.md").is_file()
        old, new = records(FRIDA)
        assert (old["tag"], new["tag"], new["origin"]) == (self.old, self.new, f"{self.url}/{self.new}.zip")

    def test_update_to_the_installed_tag_fails(self) -> None:
        result = gitnest("install", "--update", "-D", f"{FRIDA}/{self.new}/.zip", expect=1)
        assert f"Target tag is already installed: {self.new}" in result.stderr

    def test_list_installed(self) -> None:
        tags = _tags(gitnest_yaml("list", "--installed"), "github", "frida", "frida")
        assert list(tags) == [self.old, self.new]
        [item] = tags[self.new]["items"]
        assert (item["installed"], item["kind"], item["missing"], item["active"]) == (True, "archive", False, False)
        assert "from=github.com" in gitnest("list", "--installed").stdout

    def test_uninstall(self) -> None:
        gitnest("uninstall", "-y", "frida/frida")
        assert not tag_dir(FRIDA, self.old).exists()
        assert not tag_dir(FRIDA, self.new).exists()
        assert records(FRIDA) == []


@pytest.mark.slow
@pytest.mark.incremental
class TestLatestNapiInstall:
    """The default `gitnest install -D github/frida/frida`: latest release, napi .tar.gz (~50 MB)."""

    tag = ""

    def test_install_latest(self) -> None:
        info = gitnest_yaml("install", "-D", FRIDA)
        filename = info["download"]["filename"]
        assert re.fullmatch(r"frida-v\d+\.\d+\.\d+-napi-v8-linux-x64\.tar\.gz", filename)
        assert info["install"]["kind"] == "archive"
        assert any(path.endswith(".node") for path in info["install"]["extracted_paths"])
        type(self).tag = info["download"]["tag"]
        assert [record["tag"] for record in records(FRIDA)] == [self.tag]

    def test_uninstall(self) -> None:
        gitnest("uninstall", FRIDA, "--tag", self.tag)
        assert not tag_dir(FRIDA, self.tag).exists()
        assert records(FRIDA) == []
