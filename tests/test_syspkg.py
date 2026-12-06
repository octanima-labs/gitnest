from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from gitnest import syspkg
from gitnest.syspkg import PackageInfo


def _fake_run(monkeypatch, responses: dict[str, tuple[int, str, str]]) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(command: list[str]) -> tuple[int, str, str]:
        calls.append(command)
        return responses[command[0]]

    monkeypatch.setattr(syspkg, "_run", run)
    return calls


def test_read_deb_metadata(monkeypatch) -> None:
    calls = _fake_run(
        monkeypatch, {"dpkg-deb": (0, "Package: app\nVersion: 1:1.2.0-1\nArchitecture: amd64\n", "")}
    )

    info = syspkg.read_package("/apps/o/r/v1.2.0/app_1.2.0_amd64.deb")

    assert info == PackageInfo(name="app", version="1:1.2.0-1", arch="amd64", kind=".deb")
    assert calls[0][:2] == ["dpkg-deb", "-f"]


def test_read_rpm_metadata_with_epoch(monkeypatch) -> None:
    calls = _fake_run(monkeypatch, {"rpm": (0, "app\n0:1.2.0-1.fc41\nx86_64\n", "")})

    info = syspkg.read_package("app-1.2.0-1.fc41.x86_64.rpm")

    assert info == PackageInfo(name="app", version="0:1.2.0-1.fc41", arch="x86_64", kind=".rpm")
    assert "%{EPOCHNUM}:%{VERSION}-%{RELEASE}" in calls[0][3]


def test_read_package_failure_reports_tool_error(monkeypatch) -> None:
    _fake_run(monkeypatch, {"dpkg-deb": (2, "", "dpkg-deb: error: not a Debian format archive")})

    with pytest.raises(ValueError, match="not a Debian format archive"):
        syspkg.read_package("broken.deb")


def test_read_package_rejects_other_kinds() -> None:
    with pytest.raises(ValueError, match=r"Not a \.deb or \.rpm package"):
        syspkg.read_package("tool.tar.gz")


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ((0, "installed 1.2.0\n", ""), ("1.2.0",)),
        ((0, "config-files 1.2.0\n", ""), ()),
        ((1, "", "dpkg-query: no packages found matching app\n"), ()),
    ],
)
def test_installed_deb_versions(monkeypatch, result, expected) -> None:
    _fake_run(monkeypatch, {"dpkg-query": result})
    assert syspkg.installed_versions("app", ".deb") == expected


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ((0, "0:1.2.0-1\n", ""), ("0:1.2.0-1",)),
        ((0, "0:6.1.0-1\n0:6.2.0-1\n", ""), ("0:6.1.0-1", "0:6.2.0-1")),
        ((1, "package app is not installed\n", ""), ()),
    ],
)
def test_installed_rpm_versions(monkeypatch, result, expected) -> None:
    _fake_run(monkeypatch, {"rpm": result})
    assert syspkg.installed_versions("app", ".rpm") == expected


def test_commands_quote_paths_with_spaces() -> None:
    path = Path("/home/u/My Apps/OWNER/REPO/v1.2.0/app_1.2.0_amd64.deb")
    assert syspkg.install_handoff_command("apt", path) == (
        "sudo apt install '/home/u/My Apps/OWNER/REPO/v1.2.0/app_1.2.0_amd64.deb' && "
        "gitnest install --confirm '/home/u/My Apps/OWNER/REPO/v1.2.0/app_1.2.0_amd64.deb'"
    )


def test_install_command_uses_absolute_path(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert syspkg.install_command("dnf", "app.rpm") == f"sudo dnf install {tmp_path / 'app.rpm'}"


def test_untrusted_confirm_command_includes_context() -> None:
    command = syspkg.confirm_install_command("/tmp/app.deb", "PROVIDER/OWNER/REPO/TAG")
    assert command == "gitnest install --confirm --untrusted --from PROVIDER/OWNER/REPO/TAG /tmp/app.deb"


def test_confirm_command_quotes_origin() -> None:
    origin = "https://example.test/app 1.2.deb?a=1&b=2"
    command = syspkg.install_handoff_command("apt", "/tmp/app.deb", "direct/o/r/1", origin=origin)
    assert command == (
        "sudo apt install /tmp/app.deb && gitnest install --confirm --untrusted --from direct/o/r/1 "
        "--origin 'https://example.test/app 1.2.deb?a=1&b=2' /tmp/app.deb"
    )
    assert shlex.split(command.split(" && ")[1])[-2] == origin


def test_uninstall_handoff_command() -> None:
    assert syspkg.uninstall_handoff_command("zypper", "app", "owner/repo", "v1:app.rpm:t") == (
        "sudo zypper remove app && gitnest uninstall --confirm owner/repo --id v1:app.rpm:t"
    )


def test_confirm_uninstall_command_quotes_and_closes_the_handoff() -> None:
    confirm = syspkg.confirm_uninstall_command("gitlab/g1/g2/my app", "v1:app.deb:t")
    assert confirm == "gitnest uninstall --confirm 'gitlab/g1/g2/my app' --id v1:app.deb:t"
    handoff = syspkg.uninstall_handoff_command("apt", "app", "gitlab/g1/g2/my app", "v1:app.deb:t")
    assert handoff == f"sudo apt remove app && {confirm}"


@pytest.mark.parametrize(
    ("family", "kind", "manager"),
    [("debian", ".deb", "apt"), ("fedora", ".rpm", "dnf"), ("suse", ".rpm", "zypper")],
)
def test_manager_for_supported_kind(monkeypatch, family, kind, manager) -> None:
    monkeypatch.setattr(syspkg, "detect_linux_family", lambda: family)
    assert syspkg.manager_for(kind) == manager


def test_manager_for_unsupported_kind(monkeypatch) -> None:
    monkeypatch.setattr(syspkg, "detect_linux_family", lambda: None)
    with pytest.raises(ValueError, match=r"\.deb packages need a Debian-family system \(apt\)"):
        syspkg.manager_for(".deb")
    monkeypatch.setattr(syspkg, "detect_linux_family", lambda: "debian")
    with pytest.raises(ValueError, match="Fedora"):
        syspkg.manager_for(".rpm")
