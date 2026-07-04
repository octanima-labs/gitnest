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
        cleanup=True,
    )
    assert not archive_path.exists()
    assert (app_dir / "bin" / "run").read_bytes() == b"run"
    assert (app_dir / "README.md").read_bytes() == b"docs"


def test_install_zip_accepts_download_info_and_can_keep_archive(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = tmp_path / "tool.zip"
    _zip_archive(archive_path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(_download_info(archive_path), cleanup=False)

    assert result.source_path == archive_path
    assert result.destination == app_dir
    assert result.extracted_paths == (app_dir / "bin" / "run",)
    assert result.cleanup is False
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


def test_install_rejects_unsupported_files(tmp_path) -> None:
    path = tmp_path / "tool.exe"
    path.write_bytes(b"exe")

    with pytest.raises(ValueError, match="Unsupported install archive"):
        install(path)
