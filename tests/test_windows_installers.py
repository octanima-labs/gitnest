"""Windows installer handoff, confirmation, and failed-install rules (change windows-installer-handoff)."""

from __future__ import annotations

import types
from pathlib import Path

import pytest
import responses
import yaml

from gitnest import (
    InstalledProgram,
    InstallFailedError,
    confirm_windows_installer,
    install,
    install_from_url,
    list_apps,
    platforms,
    remotes,
    uninstall,
    utils,
)
from gitnest import __main__ as cli
from gitnest.platforms import Platform

GITHUB_API = "https://api.github.com/repos/apple/swift-protobuf"
WARNING = "[-]"
ERROR = "[!]"
JOPLIN = {
    "Joplin-3.7.24.AppImage": b"appimage",
    "Joplin-Setup-3.7.24.exe": b"MZ-setup",
    "JoplinPortable.exe": b"MZ-portable",
    "app-1.0.msi": b"msi",
}


class _Conf:
    def __init__(self, app_dir: Path) -> None:
        self.app_dir = app_dir
        self._entries: list[object] = []

    def get(self, key: str) -> object:
        return self.app_dir if key == "APP_DIR" else None


@pytest.fixture
def app_dir(monkeypatch, tmp_path) -> Path:
    apps = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(apps))
    monkeypatch.setattr(remotes, "CONF", _Conf(apps))
    monkeypatch.setattr(remotes, "host_package_kinds", lambda: frozenset())
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_BIN_HOME", str(tmp_path / "bin"))
    _pin_host(monkeypatch, "windows")
    return apps


@pytest.fixture
def no_processes(monkeypatch) -> list[object]:
    """Fail the test if gitnest starts any process; returns the attempted commands."""
    started: list[object] = []

    def popen(command, **kwargs):
        started.append(command)
        raise AssertionError(f"gitnest started a process: {command}")

    monkeypatch.setattr(utils.subprocess, "Popen", popen)
    return started


def _pin_host(monkeypatch, os_name: str) -> None:
    host = Platform(os_name, "x86_64", "gnu" if os_name == "linux" else None)
    monkeypatch.setattr(platforms, "detect_platform", lambda: host)


def _windows(monkeypatch, programs: tuple[InstalledProgram, ...] = ()) -> None:
    monkeypatch.setattr(utils, "_is_windows_host", lambda: True)
    monkeypatch.setattr(utils, "_installed_programs", lambda: programs)


def _file(app_dir: Path, name: str, tag: str = "v3.7.24") -> Path:
    path = app_dir.joinpath("github", "apple", "swift-protobuf", tag, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


def _records(app_dir: Path) -> list[dict]:
    metadata_file = app_dir / "installs.yaml"
    if not metadata_file.exists():
        return []
    metadata = yaml.safe_load(metadata_file.read_text())
    repo = metadata["repos"].get("github/apple/swift-protobuf")
    return repo["installs"] if repo else []


def _serve(tag: str, assets: dict[str, bytes]) -> None:
    payload = {
        "id": 1,
        "tag_name": tag,
        "name": tag,
        "html_url": f"https://github.com/apple/swift-protobuf/releases/tag/{tag}",
        "created_at": None,
        "published_at": None,
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "id": index,
                "name": name,
                "size": len(content),
                "browser_download_url": f"https://example.test/{tag}/{name}",
                "url": f"{GITHUB_API}/releases/assets/{tag}/{name}",
                "content_type": "application/octet-stream",
                "created_at": None,
                "updated_at": None,
            }
            for index, (name, content) in enumerate(assets.items(), 1)
        ],
    }
    responses.get(f"{GITHUB_API}/releases/latest", json=payload, status=200)
    for name, content in assets.items():
        responses.get(f"{GITHUB_API}/releases/assets/{tag}/{name}", body=content, status=200)


def _quoted(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


# --- handoff from a release ---------------------------------------------------


@responses.activate
def test_requested_setup_is_downloaded_and_handed_off(app_dir, no_processes) -> None:
    _serve("v3.7.24", JOPLIN)

    result = install_from_url("github/apple/swift-protobuf/*Setup*.exe")

    path = app_dir.joinpath("github", "apple", "swift-protobuf", "v3.7.24", "Joplin-Setup-3.7.24.exe")
    origin = "https://example.test/v3.7.24/Joplin-Setup-3.7.24.exe"
    assert result.install is None and result.update is None
    assert result.download.path == path and path.read_bytes() == b"MZ-setup"
    handoff = result.handoff
    assert handoff is not None
    assert handoff.kind == "windows_installer"
    assert handoff.package_manager is None and handoff.package_name is None
    assert handoff.installer_command == f"Start-Process -Wait -FilePath {_quoted(path)}"
    assert handoff.confirm_command == f"gitnest install --confirm {_quoted(path)} --origin '{origin}'"
    assert handoff.command == f"{handoff.installer_command}; {handoff.confirm_command}"
    assert no_processes == []
    assert _records(app_dir) == []


@responses.activate
def test_default_selection_installs_the_portable_executable(app_dir) -> None:
    _serve("v3.7.24", JOPLIN)

    result = install_from_url("github/apple/swift-protobuf", no_links=True)

    assert result.handoff is None
    assert result.install is not None and result.install.kind == "windows_executable"
    assert result.download.filename == "JoplinPortable.exe"


@responses.activate
def test_msi_handoff_runs_msiexec_with_a_quoted_path(app_dir, no_processes) -> None:
    _serve("v3.7.24", JOPLIN)

    result = install_from_url("github/apple/swift-protobuf", ext=".msi")

    path = result.download.path
    assert result.handoff is not None
    assert result.handoff.installer_command == (
        "Start-Process -Wait -FilePath msiexec -ArgumentList '/i', " + _quoted(Path(f'"{path}"'))
    )


@responses.activate
def test_handoff_refuses_pipx(app_dir) -> None:
    _serve("v3.7.24", JOPLIN)

    with pytest.raises(ValueError, match="cannot install Windows installers"):
        install_from_url("github/apple/swift-protobuf", ext=".msi", pipx=True)


def test_update_of_an_installer_record_keeps_failing(app_dir, no_processes) -> None:
    path = _file(app_dir, "Joplin-Setup-3.7.23.exe", "v3.7.23")
    utils._record_successful_install(
        utils._install_context(path),
        utils.InstallInfo(source_path=path, destination=path.parent, extracted_paths=(), kind="windows_installer"),
    )

    with pytest.raises(ValueError, match="Unsupported installed record for update: windows_installer"):
        install_from_url("github/apple/swift-protobuf", update=True)


# --- local installers ---------------------------------------------------------


def test_local_msi_raises_with_the_handoff_command(app_dir, no_processes) -> None:
    path = _file(app_dir, "app-1.0.msi")

    with pytest.raises(ValueError) as exc:
        install(path)

    assert str(exc.value) == (
        "gitnest does not run installers. Run in PowerShell:\n  "
        f"Start-Process -Wait -FilePath msiexec -ArgumentList '/i', '\"{path}\"'; "
        f"gitnest install --confirm {_quoted(path)}"
    )
    assert path.exists()
    assert _records(app_dir) == []


def test_local_installer_outside_the_layout_uses_placeholders(app_dir, tmp_path) -> None:
    path = tmp_path / "tool-setup.exe"
    path.write_bytes(b"MZ")

    with pytest.raises(ValueError, match=r"--untrusted --from 'PROVIDER/OWNER/REPO/TAG'"):
        install(path)


def test_untrusted_installer_names_its_release(app_dir, tmp_path) -> None:
    path = tmp_path / "tool-setup.exe"
    path.write_bytes(b"MZ")

    with pytest.raises(ValueError, match=r"--untrusted --from 'direct/vendor/tool/1\.0'"):
        install(path, untrusted=True, provider="direct", owner="vendor", repo="tool", tag="1.0")


def test_quotes_in_paths_are_doubled(monkeypatch, tmp_path) -> None:
    apps = tmp_path / "O'Neil" / ".gitnest"
    monkeypatch.setattr(utils, "CONF", _Conf(apps))
    monkeypatch.setattr(remotes, "CONF", _Conf(apps))
    _pin_host(monkeypatch, "windows")
    path = _file(apps, "tool-setup.exe")

    with pytest.raises(ValueError) as exc:
        install(path)

    command = str(exc.value).splitlines()[1].strip()
    assert "O''Neil" in command and "O'Neil" not in command.replace("O''Neil", "")


def test_install_windows_never_runs_an_installer(app_dir, no_processes) -> None:
    path = _file(app_dir, "tool-setup.exe")

    with pytest.raises(ValueError, match="gitnest does not run installers"):
        utils.install_windows(path)


# --- confirmation -------------------------------------------------------------


def test_confirm_records_the_acknowledgment(monkeypatch, app_dir) -> None:
    _windows(monkeypatch)
    path = _file(app_dir, "Joplin-Setup-3.7.24.exe")

    info = confirm_windows_installer(path, origin="https://example.test/setup.exe")

    assert info.kind == "windows_installer"
    assert info.verified is False and info.success_verified is False and info.programs == ()
    assert utils.UNVERIFIED_INSTALLER_NOTE in info.notes
    assert info.source_removed and not path.exists()
    [record] = _records(app_dir)
    assert (record["kind"], record["tag"], record["verified"], record["programs"]) == (
        "windows_installer", "v3.7.24", False, None,
    )
    assert record["origin"] == "https://example.test/setup.exe"
    assert record["selection"]["ext"] == ".exe"


def test_confirm_with_program_records_the_matches(monkeypatch, app_dir) -> None:
    _windows(monkeypatch, (InstalledProgram("Joplin 3.7.24", "3.7.24"), InstalledProgram("Git", "2.47.0")))
    path = _file(app_dir, "Joplin-Setup-3.7.24.exe")

    info = confirm_windows_installer(path, program="JOPLIN", keep_source=True)

    assert info.verified is True and info.success_verified is True
    assert info.programs == (InstalledProgram("Joplin 3.7.24", "3.7.24"),)
    assert path.exists()
    [record] = _records(app_dir)
    assert record["verified"] is True
    assert record["programs"] == [{"name": "Joplin 3.7.24", "version": "3.7.24"}]
    [item] = list_apps(installed=True).providers[0].owners[0].repos[0].tags[0].items
    assert (item.kind, item.verified, item.programs) == ("windows_installer", True, info.programs)


def test_confirm_with_unknown_program_records_nothing(monkeypatch, app_dir) -> None:
    _windows(monkeypatch, (InstalledProgram("Git", "2.47.0"),))
    path = _file(app_dir, "Joplin-Setup-3.7.24.exe")

    with pytest.raises(ValueError, match="No installed program matches 'joplin'"):
        confirm_windows_installer(path, program="joplin")

    assert path.exists()
    assert _records(app_dir) == []


def test_confirm_replaces_the_older_installer_record(monkeypatch, app_dir) -> None:
    _windows(monkeypatch)
    old = _file(app_dir, "Joplin-Setup-3.7.23.exe", "v3.7.23")
    confirm_windows_installer(old)
    new = _file(app_dir, "Joplin-Setup-3.7.24.exe")

    info = confirm_windows_installer(new)

    [record] = _records(app_dir)
    assert record["tag"] == "v3.7.24"
    assert any(note.startswith("Replaced install record v3.7.23:") for note in info.notes)
    assert not old.parent.exists()


def test_confirm_outside_windows_fails_before_any_change(app_dir) -> None:
    path = _file(app_dir, "app-setup.exe")

    with pytest.raises(ValueError, match="Windows installers can be confirmed only on Windows"):
        confirm_windows_installer(path)

    assert path.exists()
    assert _records(app_dir) == []


def test_confirm_rejects_other_files(monkeypatch, app_dir) -> None:
    _windows(monkeypatch)

    with pytest.raises(ValueError, match="not a Windows installer"):
        confirm_windows_installer(_file(app_dir, "JoplinPortable.exe"))


def test_earlier_installer_records_load_and_uninstall_with_the_note(monkeypatch, app_dir) -> None:
    path = _file(app_dir, "Joplin-Setup-3.7.24.exe")
    metadata = {
        "version": 2,
        "repos": {
            "github/apple/swift-protobuf": {
                "provider": "github",
                "owner": "apple",
                "repo": "swift-protobuf",
                "installs": [
                    {
                        "id": "old",
                        "status": "installed",
                        "tag": "v3.7.24",
                        "kind": "windows_installer",
                        "source_path": str(path),
                        "destination": str(path.parent),
                        "success_verified": True,
                        "installed_programs": ["Joplin 3.7.24 | Laurent Cozic"],
                    }
                ],
            }
        },
    }
    (app_dir / "installs.yaml").write_text(yaml.safe_dump(metadata))

    [item] = list_apps(installed=True).providers[0].owners[0].repos[0].tags[0].items
    assert (item.kind, item.verified, item.programs) == ("windows_installer", None, ())
    [removed] = uninstall("swift-protobuf").removed
    assert removed.notes == ("gitnest does not run uninstallers: remove swift-protobuf from Windows Settings > Apps.",)


def test_uninstall_note_names_the_verified_program(monkeypatch, app_dir) -> None:
    _windows(monkeypatch, (InstalledProgram("Joplin 3.7.24", "3.7.24"),))
    confirm_windows_installer(_file(app_dir, "Joplin-Setup-3.7.24.exe"), program="joplin")

    [removed] = uninstall("swift-protobuf").removed

    assert "gitnest does not run uninstallers: remove Joplin 3.7.24 from Windows Settings > Apps." in removed.notes


# --- failed installs ----------------------------------------------------------


def _pipx_fails(monkeypatch) -> None:
    monkeypatch.setattr(utils, "_run_process_output", lambda command: (7, 1, "error: no matching distribution"))


@responses.activate
def test_failed_pipx_after_download_keeps_the_file_with_a_retry_hint(monkeypatch, app_dir) -> None:
    _pin_host(monkeypatch, "linux")
    _serve("v1.0.0", {"tool-1.0.tar.gz": b"sdist"})
    _pipx_fails(monkeypatch)

    with pytest.raises(InstallFailedError) as exc:
        install_from_url("github/apple/swift-protobuf/.tar.gz", pipx=True, pipx_suffix="@2")

    path = app_dir.joinpath("github", "apple", "swift-protobuf", "v1.0.0", "tool-1.0.tar.gz")
    assert path.exists()
    assert "exited with code 1" in str(exc.value)
    assert f"Downloaded file kept at {path}" in exc.value.__notes__
    assert f"Retry with: gitnest install --pipx --suffix @2 {path}" in exc.value.__notes__
    assert _records(app_dir) == []


def test_failed_pipx_update_names_the_removed_version(monkeypatch, app_dir) -> None:
    _pin_host(monkeypatch, "linux")
    old = _file(app_dir, "tool-1.0-py3-none-any.whl", "v1.0.0")
    monkeypatch.setattr(utils, "_run_process_output", lambda command: (7, 0, "installed package tool 1.0"))
    install(old, pipx=True, keep_source=True)
    monkeypatch.setattr(utils, "_pipx_uninstall", lambda name: (8, 0, None))
    _pipx_fails(monkeypatch)
    new = _file(app_dir, "tool-2.0-py3-none-any.whl", "v2.0.0")

    with pytest.raises(InstallFailedError) as exc:
        install(new, update=True, pipx=True)

    assert "The previous version v1.0.0 was removed before the new install failed." in exc.value.__notes__
    assert _records(app_dir) == []
    assert new.exists()


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            [r"C:\Users\O'Neil\venv\Scripts\python.exe", "-m", "pipx", "install", r"C:\apps\tool 1.0.zip"],
            r"& 'C:\Users\O''Neil\venv\Scripts\python.exe' -m pipx install 'C:\apps\tool 1.0.zip'",
        ),
        ([r"C:\venv\Scripts\python.exe", "-m", "pip", "install", r"C:\a\t.whl"], r"C:\venv\Scripts\python.exe -m pip install C:\a\t.whl"),
        (["gitnest", "install", "--pipx", "--suffix", "@2", "x.zip"], "gitnest install --pipx --suffix '@2' x.zip"),
        (["tool", "$HOME", "a,b", "a;b", "(x)", "--", "it`s"], "tool '$HOME' 'a,b' 'a;b' '(x)' '--' 'it`s'"),
    ],
)
def test_powershell_command_lines(command, expected) -> None:
    from gitnest import installers

    assert installers.command_line(command, powershell=True) == expected


def test_posix_command_lines_keep_shell_quoting() -> None:
    from gitnest import installers

    assert installers.command_line(["python", "-m", "pipx", "install", "/a b/t.zip"], powershell=False) == (
        "python -m pipx install '/a b/t.zip'"
    )


@responses.activate
def test_failure_messages_use_powershell_on_windows(monkeypatch, app_dir) -> None:
    _pin_host(monkeypatch, "linux")  # the file fits; only the message form follows the Windows host
    monkeypatch.setattr(utils, "_is_windows_host", lambda: True)
    monkeypatch.setattr(utils, "_pipx_command", lambda source, suffix: ["C:/Program Files/Python/python.exe", "-m", "pipx", "install", str(source)])
    _serve("v1.0.0", {"tool-1.0.tar.gz": b"sdist"})
    _pipx_fails(monkeypatch)

    with pytest.raises(InstallFailedError) as exc:
        install_from_url("github/apple/swift-protobuf/.tar.gz", pipx=True, pipx_suffix="@2")

    path = app_dir.joinpath("github", "apple", "swift-protobuf", "v1.0.0", "tool-1.0.tar.gz")
    assert "failed: & 'C:/Program Files/Python/python.exe' -m pipx install" in str(exc.value)
    assert f"Retry with: gitnest install --pipx --suffix '@2' {path}" in exc.value.__notes__


# --- CLI ----------------------------------------------------------------------


@pytest.fixture
def cli_env(monkeypatch, app_dir) -> Path:
    monkeypatch.setattr(cli, "CONF", types.SimpleNamespace(get=lambda key: None))
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(isatty=lambda: False, readline=lambda: ""))
    return app_dir


@responses.activate
def test_cli_handoff_is_a_warning_and_exit_0(cli_env, capsys, no_processes) -> None:
    _serve("v3.7.24", JOPLIN)

    cli.main(["install", "-D", "github/apple/swift-protobuf/*Setup*.exe"])

    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"{WARNING} gitnest does not run installers. Run in PowerShell:" in captured.err
    assert "Start-Process -Wait -FilePath" in captured.err


@responses.activate
def test_cli_handoff_yaml(cli_env, capsys, no_processes) -> None:
    _serve("v3.7.24", JOPLIN)

    cli.main(["install", "--yaml", "-D", "github/apple/swift-protobuf/.msi"])

    payload = yaml.safe_load(capsys.readouterr().out)
    assert set(payload) == {"download", "handoff"}
    handoff = payload["handoff"]
    assert handoff["kind"] == "windows_installer"
    assert (handoff["package_manager"], handoff["package_name"]) == (None, None)
    assert handoff["installer_command"].startswith("Start-Process -Wait -FilePath msiexec")
    assert handoff["confirm_command"].startswith("gitnest install --confirm ")
    assert handoff["command"] == f"{handoff['installer_command']}; {handoff['confirm_command']}"


def test_cli_local_installer_exits_1_with_the_command(cli_env, capsys, no_processes) -> None:
    path = _file(cli_env, "app-1.0.msi")

    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "--yaml", str(path)])

    captured = capsys.readouterr()
    assert exc.value.code == 1
    assert captured.out == ""
    assert f"{ERROR} gitnest does not run installers" in captured.err
    assert "Start-Process -Wait -FilePath msiexec" in captured.err


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["install", "--program", "joplin", "PATH"], "--program: requires --confirm"),
        (["install", "--confirm", "--program", "app", "app_1.0_amd64.deb"], "--program: only for a Windows installer"),
    ],
)
def test_cli_program_usage_errors(cli_env, capsys, argv, message) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)

    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_cli_confirm_with_program(monkeypatch, cli_env, capsys) -> None:
    _windows(monkeypatch, (InstalledProgram("Joplin 3.7.24", "3.7.24"),))
    path = _file(cli_env, "Joplin-Setup-3.7.24.exe")

    cli.main(["install", "--yaml", "--confirm", str(path), "--program", "joplin"])

    payload = yaml.safe_load(capsys.readouterr().out)
    assert (payload["kind"], payload["verified"], payload["success_verified"]) == ("windows_installer", True, True)
    assert payload["programs"] == [{"name": "Joplin 3.7.24", "version": "3.7.24"}]
    cli.main(["list", "--installed", "--yaml"])
    listed = yaml.safe_load(capsys.readouterr().out)
    [item] = listed["providers"][0]["owners"][0]["repos"][0]["tags"][0]["items"]
    assert (item["verified"], item["programs"]) == (True, [{"name": "Joplin 3.7.24", "version": "3.7.24"}])


def test_cli_confirm_on_linux_exits_1(cli_env, capsys) -> None:
    path = _file(cli_env, "app-setup.exe")

    with pytest.raises(SystemExit) as exc:
        cli.main(["install", "--confirm", str(path)])

    assert exc.value.code == 1
    assert "Windows installers can be confirmed only on Windows" in capsys.readouterr().err


@pytest.mark.parametrize("pipx", [True, False])
def test_cli_failed_pip_or_pipx_exits_1_with_empty_stdout(monkeypatch, cli_env, tmp_path, capsys, pipx) -> None:
    _pin_host(monkeypatch, "linux")
    if pipx:
        path = _file(cli_env, "tool-1.0-py3-none-any.whl", "v1.0.0")
        _pipx_fails(monkeypatch)
        argv = ["install", "--yaml", "--pipx", str(path)]
    else:
        path = _file(cli_env, "tool-1.0-py3-none-any.whl", "v1.0.0")
        venv = tmp_path / "venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text("home = /usr\n")
        (venv / "bin" / "python").write_text("")
        monkeypatch.setattr(utils, "_run_process", lambda command: (9, 1))
        argv = ["install", "--yaml", "--venv", str(venv), str(path)]

    with pytest.raises(SystemExit) as exc:
        cli.main(argv)

    captured = capsys.readouterr()
    assert exc.value.code == 1
    assert captured.out == ""
    assert ("-m pipx install" if pipx else "-m pip install") in captured.err
    assert "exited with code 1" in captured.err
    assert path.exists()
    assert _records(cli_env) == []


# --- SHA-256 verification -------------------------------------------------------------

@responses.activate
def test_verified_installer_handoff_confirms_with_the_digest(monkeypatch, app_dir, no_processes) -> None:
    import hashlib

    digest = hashlib.sha256(b"MZ-setup").hexdigest()
    _serve("v3.7.24", JOPLIN)

    result = install_from_url("github/apple/swift-protobuf/*Setup*.exe", sha256=digest)

    assert result.handoff is not None
    assert result.handoff.confirm_command.endswith(f"--sha256 {digest}")
    _windows(monkeypatch)
    info = confirm_windows_installer(result.download.path, sha256=digest)
    assert (info.verification.status, info.verification.source) == ("verified", "user")  # type: ignore[union-attr]
    assert _records(app_dir)[0]["sha256"] == digest
