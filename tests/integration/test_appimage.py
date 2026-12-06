"""Neovim AppImage: configured preferences, launcher, kind-locked update, and uninstall."""

from __future__ import annotations

import pytest
from conftest import (
    BIN_DIR,
    NVIM,
    NVIM_NEW,
    NVIM_OLD,
    conf,
    gitnest,
    gitnest_yaml,
    records,
    run,
    tag_dir,
)

APPIMAGE = "nvim-linux-x86_64.appimage"
PREFER_APPIMAGE = {"assets": {"linux": {"preferred_extensions": [".AppImage"]}}}


def nvim_version() -> str:
    # Containers have no FUSE; AppImages can still run by extracting themselves.
    result = run(BIN_DIR / "nvim", "--version", env={"APPIMAGE_EXTRACT_AND_RUN": "1"})
    return result.stdout.splitlines()[0]


@pytest.mark.incremental
class TestAppImageLifecycle:
    def test_install_with_preferences(self) -> None:
        with conf(PREFER_APPIMAGE):
            info = gitnest_yaml("install", "-D", "-l", f"nvim:{APPIMAGE}", f"{NVIM}/{NVIM_OLD}")
        assert info["download"]["filename"] == APPIMAGE
        assert info["install"]["kind"] == "appimage"
        path = tag_dir(NVIM, NVIM_OLD) / APPIMAGE
        assert (BIN_DIR / "nvim").resolve() == path
        assert nvim_version() == f"NVIM {NVIM_OLD}"

    def test_update_keeps_the_appimage_kind_without_preferences(self) -> None:
        report = gitnest_yaml("install", "--update", "--dry-run", "-D", f"{NVIM}/{NVIM_NEW}")
        assert (report["result"], report["selected"], report["ext"]) == ("selected", APPIMAGE, ".appimage")
        info = gitnest_yaml("install", "--update", "-D", f"{NVIM}/{NVIM_NEW}")
        assert info["update"]["install"]["kind"] == "appimage"
        assert info["update"]["switch"]["previous_tag"] == NVIM_OLD
        assert nvim_version() == f"NVIM {NVIM_NEW}"
        assert (tag_dir(NVIM, NVIM_OLD) / APPIMAGE).is_file()

    def test_switch_back_to_the_old_appimage(self) -> None:
        gitnest("switch", "neovim", NVIM_OLD)
        assert (BIN_DIR / "nvim").resolve() == tag_dir(NVIM, NVIM_OLD) / APPIMAGE
        assert nvim_version() == f"NVIM {NVIM_OLD}"

    def test_uninstalling_the_active_version_promotes_the_other(self) -> None:
        info = gitnest_yaml("uninstall", "neovim", "--tag", NVIM_OLD)
        assert info["promoted"]["tag"] == NVIM_NEW
        assert nvim_version() == f"NVIM {NVIM_NEW}"
        assert not tag_dir(NVIM, NVIM_OLD).exists()

    def test_uninstall(self) -> None:
        gitnest("uninstall", "neovim")
        assert not (BIN_DIR / "nvim").exists()
        assert not tag_dir(NVIM, NVIM_NEW).exists()
        assert records(NVIM) == []
