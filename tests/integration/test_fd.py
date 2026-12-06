"""fd: real binaries in tar.gz/zip archives, launchers, updates, and untrusted installs."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conftest import (
    APP_DIR,
    BIN_DIR,
    FD,
    HOME,
    gitnest,
    gitnest_yaml,
    records,
    run,
    tag_dir,
)

SHORTCUTS = HOME / ".local" / "share" / "applications"


def version(launcher: Path) -> str:
    return run(launcher, "--version").stdout.strip()


@pytest.mark.incremental
class TestLinksLifecycle:
    old, musl, new = "v10.5.1", "v10.5.0", "v10.5.2"

    def test_install_with_link(self) -> None:
        info = gitnest_yaml("install", "-D", "-l", "fd:fd", f"{FD}/{self.old}")
        assert info["download"]["filename"] == f"fd-{self.old}-x86_64-unknown-linux-gnu.tar.gz"
        destination = tag_dir(FD, self.old)
        link = BIN_DIR / "fd"
        assert link.is_symlink()
        assert link.resolve() == destination / "fd"
        assert version(link) == "fd 10.5.1"
        assert info["install"]["shortcut_paths"] == [str(SHORTCUTS / "gitnest-fd.desktop")]
        [record] = records(FD)
        assert record["link_paths"] == [str(link)]
        assert record["selection"]["libc"] == "gnu"
        assert record["origin"].endswith(f"/releases/download/{self.old}/fd-{self.old}-x86_64-unknown-linux-gnu.tar.gz")

    def test_taken_launcher_name_fails_before_installing(self) -> None:
        result = gitnest("install", "-D", "-l", "fd:fd", "--asset-name", "musl", f"{FD}/{self.musl}", expect=1)
        assert f"Launcher path already exists: {BIN_DIR / 'fd'}" in result.stderr
        archive = f"fd-{self.musl}-x86_64-unknown-linux-musl.tar.gz"
        assert [path.name for path in tag_dir(FD, self.musl).iterdir()] == [archive]  # extraction rolled back
        assert version(BIN_DIR / "fd") == "fd 10.5.1"
        assert [record["tag"] for record in records(FD)] == [self.old]

    def test_second_record_with_another_launcher(self) -> None:
        result = gitnest("install", "-D", "-l", "fd-musl:fd", "--asset-name", "musl", f"{FD}/{self.musl}")
        assert "Reusing downloaded" in result.stderr
        assert version(BIN_DIR / "fd-musl") == "fd 10.5.0"
        assert sorted(record["tag"] for record in records(FD)) == [self.musl, self.old]

    def test_uninstalling_several_versions_needs_yes_without_a_terminal(self) -> None:
        result = gitnest("uninstall", "fd", expect=1)
        assert "Pass -y/--yes" in result.stderr
        assert len(records(FD)) == 2

    def test_uninstall_one_version_while_another_stays_active(self) -> None:
        info = gitnest_yaml("uninstall", "sharkdp/fd", "--tag", self.musl)
        [removed] = info["removed"]
        assert str(BIN_DIR / "fd-musl") in removed["removed_paths"]
        assert info["promoted"] is None
        assert not (BIN_DIR / "fd-musl").exists()
        assert not tag_dir(FD, self.musl).exists()
        assert version(BIN_DIR / "fd") == "fd 10.5.1"

    def test_update_keeps_the_old_version_and_moves_the_launcher(self) -> None:
        info = gitnest_yaml("install", "--update", "-D", f"{FD}/{self.new}")
        assert info["download"]["filename"] == f"fd-{self.new}-x86_64-unknown-linux-gnu.tar.gz"
        switch = info["update"]["switch"]
        assert (switch["previous_tag"], switch["tag"], switch["link_paths"]) == (self.old, self.new, [str(BIN_DIR / "fd")])
        assert version(BIN_DIR / "fd") == "fd 10.5.2"
        assert (tag_dir(FD, self.old) / "fd").is_file()
        old, new = records(FD)
        assert (old["tag"], old["link_paths"], new["tag"]) == (self.old, [], self.new)
        assert new["selection"]["source_url"] == f"{FD}/{self.new}"
        assert "active" in gitnest("list", "--installed").stdout

    def test_update_to_the_installed_tag_fails(self) -> None:
        result = gitnest("install", "--update", "-D", f"{FD}/{self.new}", expect=1)
        assert f"Target tag is already installed: {self.new}" in result.stderr

    def test_switch_rolls_back_and_forward(self) -> None:
        info = gitnest_yaml("switch", "fd", self.old)
        assert (info["tag"], info["previous_tag"]) == (self.old, self.new)
        assert version(BIN_DIR / "fd") == "fd 10.5.1"
        assert str(tag_dir(FD, self.old) / "fd") in (SHORTCUTS / "gitnest-fd.desktop").read_text()
        gitnest("switch", FD, self.new)
        assert version(BIN_DIR / "fd") == "fd 10.5.2"

    def test_uninstall_keeps_a_launcher_it_no_longer_owns(self) -> None:
        launcher = BIN_DIR / "fd"
        launcher.unlink()
        launcher.write_text("#!/bin/sh\necho mine\n")
        info = gitnest_yaml("uninstall", "-y", FD)
        assert [item["tag"] for item in info["removed"]] == [self.old, self.new]
        kept = [path for item in info["removed"] for path in item["kept_paths"]]
        removed = [path for item in info["removed"] for path in item["removed_paths"]]
        assert kept == [str(launcher)]
        assert str(SHORTCUTS / "gitnest-fd.desktop") in removed
        assert launcher.read_text() == "#!/bin/sh\necho mine\n"
        assert records(FD) == []
        launcher.unlink()


@pytest.mark.incremental
class TestForeignArchives:
    """macOS and Windows archives are refused before downloading unless --ignore-platform."""

    macos, windows = "v10.3.0", "v10.4.1"

    def test_macos_archive_is_refused_before_downloading(self) -> None:
        result = gitnest("install", "-D", "--os", "macos", "--no-links", f"{FD}/{self.macos}", expect=1)
        assert f"fd-{self.macos}-x86_64-apple-darwin.tar.gz is built for macos, not for this machine (linux/x86_64 (gnu))" in result.stderr
        assert not tag_dir(FD, self.macos).exists()
        assert records(FD) == []

    def test_macos_archive_installs_with_ignore_platform(self) -> None:
        info = gitnest_yaml("install", "-D", "--os", "macos", "--no-links", "--ignore-platform", f"{FD}/{self.macos}")
        assert info["download"]["filename"] == f"fd-{self.macos}-x86_64-apple-darwin.tar.gz"
        assert info["install"]["kind"] == "archive"
        assert (tag_dir(FD, self.macos) / "fd").is_file()
        [record] = records(FD)
        assert record["selection"]["os"] == "macos"

    def test_tar_extraction_keeps_executable_bits(self) -> None:
        assert os.access(tag_dir(FD, self.macos) / "fd", os.X_OK)

    def test_windows_archive_installs_with_ignore_platform(self) -> None:
        gitnest("install", "-D", "--os", "windows", "--no-links", f"{FD}/{self.windows}", expect=1)
        info = gitnest_yaml("install", "-D", "--os", "windows", "--no-links", "--ignore-platform", f"{FD}/{self.windows}")
        assert info["download"]["filename"] == f"fd-{self.windows}-x86_64-pc-windows-msvc.zip"
        assert info["install"]["kind"] == "archive"
        assert (tag_dir(FD, self.windows) / "fd.exe").is_file()
        assert info["install"]["link_paths"] == []

    def test_uninstall_both(self) -> None:
        gitnest("uninstall", FD, "--tag", self.macos)
        gitnest("uninstall", FD, "--tag", self.windows)
        assert records(FD) == []


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An fd archive downloaded outside gitnest, as a user would for a manual install."""
    tag = TestUntrustedDirect.tag
    path = tmp_path_factory.mktemp("manual") / "fd.tar.gz"
    url = f"https://github.com/sharkdp/fd/releases/download/{tag}/fd-{tag}-x86_64-unknown-linux-musl.tar.gz"
    run("curl", "--fail", "--silent", "--location", "--output", path, url)
    return path


@pytest.mark.incremental
class TestUntrustedDirect:
    tag = "v10.5.2"
    origin = "https://example.org/fd.tar.gz"
    repo_key = "direct/sharkdp/fd"

    def test_outside_app_dir_requires_untrusted(self, source: Path) -> None:
        result = gitnest("install", source, expect=1)
        assert "Cannot install a source outside APP_DIR" in result.stderr
        assert "--untrusted --from" in result.stderr

    def test_untrusted_requires_from(self, source: Path) -> None:
        result = gitnest("install", "--untrusted", source, expect=1)
        assert "--untrusted requires --from" in result.stderr

    def test_direct_cannot_download(self) -> None:
        result = gitnest("install", "-D", "direct/sharkdp/fd/10.5.2", expect=1)
        assert "gitnest install --untrusted --from direct/sharkdp/fd/TAG PATH" in result.stderr

    def test_untrusted_direct_install(self, source: Path) -> None:
        info = gitnest_yaml(
            "install", "--untrusted", "--from", "direct/sharkdp/fd/10.5.2", "--origin", self.origin,
            "--keep-source", "-l", "fdd:fd", source,
        )
        assert info["destination"] == str(APP_DIR / "direct" / "sharkdp" / "fd" / "10.5.2")
        assert source.is_file()
        assert version(BIN_DIR / "fdd") == "fd 10.5.2"
        [record] = records(self.repo_key)
        assert (record["provider"], record["origin"], record["selection"]) == ("direct", self.origin, None)
        assert "from=example.org" in gitnest("list", "--installed").stdout

    def test_uninstall_keep_source(self) -> None:
        destination = APP_DIR / "direct" / "sharkdp" / "fd" / "10.5.2"
        gitnest("uninstall", self.repo_key, "--keep-source")
        assert not (BIN_DIR / "fdd").exists()
        assert (destination / "fd").is_file()
        assert records(self.repo_key) == []
