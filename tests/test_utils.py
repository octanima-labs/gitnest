from __future__ import annotations

import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from gtr import DownloadInfo, InstallInfo, ReleaseInfo, install
from gtr import utils


class _Conf:
    def __init__(self, app_dir: Path) -> None:
        self.app_dir = app_dir

    def get(self, key: str) -> object:
        if key == "APP_DIR":
            return self.app_dir
        return None


def _tar_archive(path: Path, files: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        dirs = {str(Path(name).parent) for name in files if str(Path(name).parent) != "."}
        for directory in sorted(item for item in dirs if item):
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))


def _zip_archive(path: Path, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)


def _download_info(path: Path) -> DownloadInfo:
    release = ReleaseInfo(
        id=1,
        tag_name="v1.0.0",
        name=None,
        url="https://example.test/release",
        created_at=None,
        published_at=None,
        classification="stable",
        assets=(),
        raw={},
    )
    return DownloadInfo(
        path=path,
        source_url="https://example.test/archive.zip",
        filename=path.name,
        tag_name="v1.0.0",
        source="archive",
        size=path.stat().st_size,
        release=release,
        asset=None,
    )


def test_install_tar_strips_single_root_and_cleans_up(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = tmp_path / "tool.tar.gz"
    _tar_archive(archive_path, {"tool/bin/run": b"run", "tool/README.md": b"docs"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(archive_path)

    assert result == InstallInfo(
        source_path=archive_path,
        destination=app_dir,
        extracted_paths=(app_dir / "bin", app_dir / "bin" / "run", app_dir / "README.md"),
        kind="archive",
        source_removed=True,
    )
    assert not archive_path.exists()
    assert (app_dir / "bin" / "run").read_bytes() == b"run"
    assert (app_dir / "README.md").read_bytes() == b"docs"


def test_install_zip_accepts_download_info_and_can_keep_source(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = tmp_path / "tool.zip"
    _zip_archive(archive_path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(_download_info(archive_path), keep_source=True)

    assert result.source_path == archive_path
    assert result.destination == app_dir
    assert result.extracted_paths == (app_dir / "bin" / "run",)
    assert result.keep_source is True
    assert result.source_removed is False
    assert archive_path.exists()
    assert (app_dir / "bin" / "run").read_bytes() == b"run"


def test_install_fails_if_target_exists(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = tmp_path / "tool.zip"
    (app_dir / "bin").mkdir(parents=True)
    (app_dir / "bin" / "run").write_bytes(b"existing")
    _zip_archive(archive_path, {"tool/bin/run": b"new"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(FileExistsError):
        install(archive_path)

    assert archive_path.exists()
    assert (app_dir / "bin" / "run").read_bytes() == b"existing"


def test_install_rejects_zip_path_traversal(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = tmp_path / "evil.zip"
    _zip_archive(archive_path, {"../evil.txt": b"evil"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="Unsafe archive member path"):
        install(archive_path)

    assert not (tmp_path / "evil.txt").exists()
    assert archive_path.exists()


def test_install_rejects_tar_links(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = tmp_path / "evil.tar"
    with tarfile.open(archive_path, "w") as archive:
        info = tarfile.TarInfo("tool/link")
        info.type = tarfile.SYMTYPE
        info.linkname = "../outside"
        archive.addfile(info)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="Archive links are not supported"):
        install(archive_path)


class _Process:
    def __init__(self, pid: int, exit_code: int) -> None:
        self.pid = pid
        self.exit_code = exit_code

    def wait(self) -> int:
        return self.exit_code


def test_install_msi_executes_on_windows_and_deletes_on_success(monkeypatch, tmp_path) -> None:
    path = tmp_path / "tool.msi"
    path.write_bytes(b"msi")
    called: dict[str, object] = {}

    def popen(command: list[str]) -> _Process:
        called["command"] = command
        return _Process(pid=123, exit_code=0)

    monkeypatch.setattr(utils.sys, "platform", "win32")
    monkeypatch.setattr(utils.subprocess, "Popen", popen)

    result = install(path)

    assert result.kind == "windows_installer"
    assert called == {"command": ["msiexec", "/i", str(path)]}
    assert result.process_id == 123
    assert result.exit_code == 0
    assert result.source_removed is True
    assert not path.exists()


def test_install_msi_raises_on_non_windows(tmp_path) -> None:
    path = tmp_path / "tool.msi"
    path.write_bytes(b"msi")

    with pytest.raises(RuntimeError, match="MSI installers can only be executed on Windows"):
        install(path)


def test_install_setup_exe_executes_and_keeps_source_on_nonzero_exit(monkeypatch, tmp_path) -> None:
    path = tmp_path / "tool-setup.exe"
    path.write_bytes(b"exe")
    called: dict[str, object] = {}

    def popen(command: list[str]) -> _Process:
        called["command"] = command
        return _Process(pid=456, exit_code=1)

    monkeypatch.setattr(utils.subprocess, "Popen", popen)

    result = install(path)

    assert result.kind == "windows_installer"
    assert called == {"command": [str(path)]}
    assert result.process_id == 456
    assert result.exit_code == 1
    assert result.source_removed is False
    assert path.exists()


def test_install_setup_exe_keep_source_prevents_delete_on_success(monkeypatch, tmp_path) -> None:
    path = tmp_path / "tool-setup.exe"
    path.write_bytes(b"exe")
    monkeypatch.setattr(utils.subprocess, "Popen", lambda command: _Process(pid=789, exit_code=0))

    result = install(path, keep_source=True)

    assert result.kind == "windows_installer"
    assert result.keep_source is True
    assert result.source_removed is False
    assert result.exit_code == 0
    assert path.exists()


def test_install_classifies_exe_as_standalone_executable(tmp_path) -> None:
    path = tmp_path / "tool.exe"
    path.write_bytes(b"exe")

    result = install(path)

    assert result.kind == "windows_executable"
    assert result.executable_paths == (path,)
    assert result.source_removed is False
    assert path.exists()


def test_install_appimage_moves_to_app_dir_and_marks_executable(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = tmp_path / "Tool.AppImage"
    path.write_bytes(b"appimage")
    path.chmod(0o600)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path)
    installed_path = app_dir / "Tool.AppImage"

    assert result.kind == "appimage"
    assert result.source_path == path
    assert result.destination == app_dir
    assert result.extracted_paths == (installed_path,)
    assert result.executable_paths == (installed_path,)
    assert result.source_removed is True
    assert not path.exists()
    assert installed_path.exists()
    assert installed_path.stat().st_mode & 0o111


def test_install_appimage_keeps_file_already_in_app_dir(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    app_dir.mkdir()
    path = app_dir / "Tool.AppImage"
    path.write_bytes(b"appimage")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path)

    assert result.extracted_paths == (path,)
    assert result.source_removed is False
    assert path.exists()
    assert path.stat().st_mode & 0o111


def test_install_appimage_fails_if_destination_exists(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    app_dir.mkdir()
    path = tmp_path / "Tool.AppImage"
    path.write_bytes(b"new")
    (app_dir / "Tool.AppImage").write_bytes(b"existing")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(FileExistsError):
        install(path)

    assert path.exists()
    assert (app_dir / "Tool.AppImage").read_bytes() == b"existing"


def test_install_app_bundle_classifies_directory(tmp_path) -> None:
    path = tmp_path / "Tool.app"
    path.mkdir()

    result = install(path)

    assert result.kind == "app_bundle"
    assert result.source_path == path
    assert result.destination == tmp_path
    assert result.extracted_paths == (path,)
    assert result.source_removed is False


def test_install_rejects_unsupported_files(tmp_path) -> None:
    path = tmp_path / "tool.dmg"
    path.write_bytes(b"dmg")

    with pytest.raises(ValueError, match="Unsupported install archive"):
        install(path)
