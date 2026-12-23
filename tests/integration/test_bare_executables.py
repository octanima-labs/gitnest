"""asciinema bare executables: selection, launcher without shortcut, kind-locked update, switch, uninstall."""

from __future__ import annotations

import pytest
from conftest import (
    ASCIINEMA,
    ASCIINEMA_NEW,
    ASCIINEMA_OLD,
    BIN_DIR,
    HOME,
    dry_run,
    gitnest,
    gitnest_yaml,
    records,
    run,
    tag_dir,
)

GNU = "asciinema-x86_64-unknown-linux-gnu"
SHORTCUT = HOME / ".local" / "share" / "applications" / "gitnest-asciinema.desktop"


def asciinema_version() -> str:
    return run(BIN_DIR / "asciinema", "--version").stdout.strip()


def test_selection_per_platform() -> None:
    target = f"{ASCIINEMA}/{ASCIINEMA_NEW}"
    assert dry_run(target)["selected"] == GNU
    assert dry_run("--os", "macos", "--arch", "arm64", target)["selected"] == "asciinema-aarch64-apple-darwin"
    windows = dry_run("--os", "windows", "--ext", "executable", target)
    assert windows["result"] == "no_match"


@pytest.mark.incremental
class TestBareExecutableLifecycle:
    def test_install_with_a_launcher(self) -> None:
        info = gitnest_yaml("install", "-D", "-l", "asciinema", f"{ASCIINEMA}/{ASCIINEMA_OLD}")
        assert info["download"]["filename"] == GNU
        assert info["install"]["kind"] == "executable"
        assert info["install"]["shortcut_paths"] == []
        assert (BIN_DIR / "asciinema").resolve() == tag_dir(ASCIINEMA, ASCIINEMA_OLD) / GNU
        assert not SHORTCUT.exists()
        assert ASCIINEMA_OLD.removeprefix("v") in asciinema_version()

    def test_update_keeps_the_kind(self) -> None:
        info = gitnest_yaml("install", "--update", "-D", f"{ASCIINEMA}/{ASCIINEMA_NEW}")
        assert info["update"]["install"]["kind"] == "executable"
        assert info["update"]["switch"]["previous_tag"] == ASCIINEMA_OLD
        assert ASCIINEMA_NEW.removeprefix("v") in asciinema_version()
        assert (tag_dir(ASCIINEMA, ASCIINEMA_OLD) / GNU).is_file()

    def test_switch_back(self) -> None:
        gitnest("switch", "asciinema", ASCIINEMA_OLD)
        assert ASCIINEMA_OLD.removeprefix("v") in asciinema_version()

    def test_listed_as_executable(self) -> None:
        listing = gitnest_yaml("list", "--installed")
        kinds = {
            item["kind"]
            for provider in listing["providers"]
            for owner in provider["owners"]
            for repo in owner["repos"]
            if repo["name"] == "asciinema"
            for tag in repo["tags"]
            for item in tag["items"]
        }
        assert kinds == {"executable"}

    def test_uninstall(self) -> None:
        gitnest("uninstall", "asciinema", "-y")
        assert not (BIN_DIR / "asciinema").exists()
        assert not tag_dir(ASCIINEMA, ASCIINEMA_OLD).exists()
        assert not tag_dir(ASCIINEMA, ASCIINEMA_NEW).exists()
        assert records(ASCIINEMA) == []
