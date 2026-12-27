"""System package handoff with a real apt/dpkg: gitnest prints commands, the tests run them verbatim."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import FD, FD_DEB_TAG, gitnest, gitnest_yaml, records, run, tag_dir

TAG = FD_DEB_TAG
VERSION = TAG.removeprefix("v")
DEB = f"fd_{VERSION}_amd64.deb"
URL = f"https://github.com/sharkdp/fd/releases/download/{TAG}/{DEB}"
DEB_SHA = "0e44eb5fca93f09bc6f5430b90acdf44c8e069d0a903700aeb4820629337b67b"  # GitHub's digest of DEB
SYSTEM_FD = Path("/usr/bin/fd")


def shell(command: str, expect: int | None = 0) -> str:
    return run("bash", "-c", command, expect=expect).output


@pytest.mark.incremental
class TestDebHandoff:
    remove_command = ""

    def test_foreign_architecture_is_refused_before_downloading(self) -> None:
        result = gitnest("install", "-D", "--arch", "arm64", f"{FD}/{TAG}/.deb", expect=1)
        assert f"fd_{VERSION}_arm64.deb is built for arm64, not for this machine" in result.stderr
        assert not tag_dir(FD, TAG).exists()
        assert records(FD) == []

    def test_download_prints_the_handoff(self) -> None:
        info = gitnest_yaml("install", "-D", f"{FD}/{TAG}/.deb")
        path = tag_dir(FD, TAG) / DEB
        assert info["download"]["path"] == str(path)
        assert info.get("install") is None
        assert info["handoff"]["package_manager"] == "apt"
        assert info["handoff"]["command"] == (
            f"sudo apt install {path} && gitnest install --confirm --origin {URL} --sha256 {DEB_SHA} {path}"
        )
        assert info["download"]["verification"]["source"] == "forge"
        assert records(FD) == []

    def test_local_package_install_fails_with_the_command(self) -> None:
        path = tag_dir(FD, TAG) / DEB
        result = gitnest("install", path, expect=1)
        assert f"sudo apt install {path} && gitnest install --confirm {path}" in result.stderr

    def test_confirm_requires_the_installed_package(self) -> None:
        result = gitnest("install", "--confirm", tag_dir(FD, TAG) / DEB, expect=1)
        assert f"Package fd {VERSION} is not installed" in result.stderr

    def test_run_handoff_and_confirm(self) -> None:
        path = tag_dir(FD, TAG) / DEB
        shell(f"sudo apt install {path} && gitnest install --confirm --origin {URL} --sha256 {DEB_SHA} {path}")
        assert run(SYSTEM_FD, "--version").stdout.strip() == f"fd {VERSION}"
        [record] = records(FD)
        assert (record["kind"], record["package_name"], record["package_version"], record["package_manager"]) == (
            "system_package", "fd", VERSION, "apt",
        )
        assert record["origin"] == URL
        assert (record["sha256"], record["digest_source"]) == (DEB_SHA, "user")

    def test_uninstall_prints_the_handoff_and_keeps_the_record(self) -> None:
        [record] = records(FD)
        [info] = gitnest_yaml("uninstall", FD)["removed"]
        confirm = f"gitnest uninstall --confirm {FD} --id {record['id']}"
        assert info["handoff"] == {
            "kind": "system_package",
            "installer_command": None,
            "package_manager": "apt",
            "command": f"sudo apt remove fd && {confirm}",
            "confirm_command": confirm,
            "package_name": "fd",
        }
        assert "handoff_command" not in info
        assert info["metadata_removed"] is False
        assert len(records(FD)) == 1
        type(self).remove_command = info["handoff"]["command"]

    def test_uninstall_confirm_requires_removal(self) -> None:
        result = gitnest("uninstall", "--confirm", FD, expect=1)
        assert "Package fd is still installed" in result.stderr

    def test_run_removal_handoff(self) -> None:
        shell(self.remove_command)
        assert not SYSTEM_FD.exists()
        assert records(FD) == []
