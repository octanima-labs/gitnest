from __future__ import annotations

import hashlib
import io
import os
import shlex
import sys
import tarfile
import types
import zipfile
from contextlib import contextmanager
from pathlib import Path
from shutil import rmtree

import pytest
import responses
import yaml

from gitnest import (
    DigestMismatchError,
    DigestRequiredError,
    DownloadInfo,
    HandoffInfo,
    InstallInfo,
    ReleaseInfo,
    confirm_system_package,
    install,
    install_from_url,
    list_apps,
    platforms,
    remotes,
    resolve_install_url,
    syspkg,
    uninstall,
    update,
    utils,
)
from gitnest.digests import Verification, file_sha256
from gitnest.platforms import Platform
from gitnest.syspkg import PackageInfo


class _Conf:
    def __init__(self, app_dir: Path, **values: object) -> None:
        self.app_dir = app_dir
        self.values = values
        self._entries = [types.SimpleNamespace(key=key) for key in values]

    def get(self, key: str) -> object:
        if key == "APP_DIR":
            return self.app_dir
        return self.values.get(key)


@pytest.fixture(autouse=True)
def _isolated_providers(monkeypatch, tmp_path) -> None:
    # Provider names come from remotes.CONF; keep the real user configuration out of tests.
    monkeypatch.setattr(remotes, "CONF", _Conf(tmp_path / "apps"))
    # Launchers and shortcuts go under tmp_path, never the real ~/.local.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_BIN_HOME", str(tmp_path / "bin"))
    # install() refuses files built for another platform; pin the host so results never depend on it.
    _pin_host(monkeypatch, "linux")


def _pin_host(monkeypatch, os_name: str) -> None:
    host = Platform(os_name, "x86_64", "gnu" if os_name == "linux" else None)
    monkeypatch.setattr(platforms, "detect_platform", lambda: host)


def _tar_archive(path: Path, files: dict[str, bytes], modes: dict[str, int] | None = None) -> None:
    with tarfile.open(path, "w:gz") as archive:
        dirs = {str(Path(name).parent) for name in files if str(Path(name).parent) != "."}
        for directory in sorted(item for item in dirs if item):
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = (modes or {}).get(name, 0o644)
            archive.addfile(info, io.BytesIO(content))


def _zip_archive(path: Path, files: dict[str, bytes], modes: dict[str, int] | None = None) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (modes or {}).get(name, 0o644) << 16
            archive.writestr(info, content)


def _downloaded_path(app_dir: Path, filename: str) -> Path:
    path = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _downloaded_tag_path(app_dir: Path, tag: str, filename: str) -> Path:
    path = app_dir / "github" / "apple" / "swift-protobuf" / tag / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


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


def _write_install_record(
    app_dir: Path,
    *,
    provider: str = "github",
    owner: str = "apple",
    repo: str = "swift-protobuf",
    tag: str = "v1.0.0",
    install_id: str = "install-1",
    kind: str = "archive",
    link_paths: tuple[Path, ...] = (),
    shortcut_paths: tuple[Path, ...] = (),
    pipx_name: str | None = None,
    pipx_suffix: str | None = None,
    source_name: str = "tool.zip",
    installed_at: str = "2026-07-06T00:00:00+00:00",
) -> Path:
    destination = app_dir / provider / owner / repo / tag
    destination.mkdir(parents=True, exist_ok=True)
    source_path = destination / source_name
    source_path.write_bytes(b"source")
    (destination / "bin").mkdir(exist_ok=True)
    executable = destination / "bin" / "tool"
    executable.write_bytes(b"run")
    # Launchers that do not exist yet are created as gitnest would, pointing to the executable.
    for link in link_paths:
        if not (link.exists() or link.is_symlink()):
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(executable)
    for shortcut in shortcut_paths:
        if not shortcut.exists():
            shortcut.parent.mkdir(parents=True, exist_ok=True)
            shortcut.write_text(f'[Desktop Entry]\nExec="{executable}"\n')
    metadata_path = app_dir / "installs.yaml"
    repo_key = f"{provider}/{owner}/{repo}"
    metadata = yaml.safe_load(metadata_path.read_text()) if metadata_path.exists() else None
    if metadata is None:
        metadata = {"version": 2, "repos": {}}
    repo_data = metadata["repos"].setdefault(
        repo_key,
        {"provider": provider, "owner": owner, "repo": repo, "installs": []},
    )
    repo_data["installs"].append(
        {
            "id": install_id,
            "status": "installed",
            "provider": provider,
            "owner": owner,
            "repo": repo,
            "tag": tag,
            "installed_at": installed_at,
            "source_path": str(source_path),
            "destination": str(destination),
            "kind": kind,
            "extracted_paths": [str(executable)],
            "executable_paths": [str(executable)],
            "link_paths": [str(path) for path in link_paths],
            "shortcut_paths": [str(path) for path in shortcut_paths],
            "pipx_name": pipx_name,
            "pipx_suffix": pipx_suffix,
            "keep_source": False,
            "source_removed": False,
            "notes": [],
            "process_id": None,
            "exit_code": None,
            "success_verified": False,
            "verified_paths": [],
            "installed_programs": [],
        }
    )
    metadata_path.write_text(yaml.safe_dump(metadata, sort_keys=False))
    return destination


def test_install_tar_strips_single_root_and_cleans_up(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.tar.gz")
    destination = archive_path.parent
    _tar_archive(archive_path, {"tool/bin/run": b"run", "tool/README.md": b"docs"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    digest = file_sha256(archive_path)

    result = install(archive_path)

    assert result == InstallInfo(
        source_path=archive_path,
        destination=destination,
        extracted_paths=(destination / "bin", destination / "bin" / "run", destination / "README.md"),
        kind="archive",
        source_removed=True,
        verification=Verification("unverified", sha256=digest),
    )
    assert not archive_path.exists()
    assert (destination / "bin" / "run").read_bytes() == b"run"
    assert (destination / "README.md").read_bytes() == b"docs"


def test_install_zip_accepts_download_info_and_can_keep_source(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    destination = archive_path.parent
    _zip_archive(archive_path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(_download_info(archive_path), keep_source=True)

    assert result.source_path == archive_path
    assert result.destination == destination
    assert result.extracted_paths == (destination / "bin" / "run",)
    assert result.keep_source is True
    assert result.source_removed is False
    assert archive_path.exists()
    assert (destination / "bin" / "run").read_bytes() == b"run"


@pytest.mark.parametrize("filename", ["tool.tar.gz", "tool.zip"])
def test_archive_extraction_reports_progress(monkeypatch, tmp_path, filename) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, filename)
    files = {"tool/bin/run": b"r" * (utils.EXTRACT_CHUNK_SIZE + 5), "tool/README.md": b"docs"}
    (_tar_archive if filename.endswith(".tar.gz") else _zip_archive)(archive_path, files)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    recorded: list[tuple[str, int, int]] = []

    @contextmanager
    def progress(description, total):
        received = [0]
        yield lambda count: received.__setitem__(0, received[0] + count)
        recorded.append((description, total, received[0]))

    monkeypatch.setattr(utils.ui, "progress_bytes", progress)

    install(archive_path)

    size = utils.EXTRACT_CHUNK_SIZE + 9
    assert recorded == [(f"Extracting {filename}", size, size)]
    assert (archive_path.parent / "bin" / "run").stat().st_size == utils.EXTRACT_CHUNK_SIZE + 5


def test_install_records_metadata_for_successful_installs(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    home = tmp_path / "home"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/run": b"#!/bin/sh\nexit 0\n"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(utils.sys, "platform", "linux")

    result = install(archive_path, links=(("Toolbox", "bin/run"),))

    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    install_record = metadata["repos"]["github/apple/swift-protobuf"]["installs"][0]
    assert metadata["version"] == 2
    assert install_record["status"] == "installed"
    assert install_record["provider"] == "github"
    assert install_record["owner"] == "apple"
    assert install_record["repo"] == "swift-protobuf"
    assert install_record["tag"] == "v1.0.0"
    assert install_record["kind"] == "archive"
    assert install_record["source_path"] == str(archive_path)
    assert install_record["destination"] == str(result.destination)
    assert install_record["extracted_paths"] == [str(path) for path in result.extracted_paths]
    assert install_record["executable_paths"] == [str(path) for path in result.executable_paths]
    assert install_record["link_paths"] == [str(path) for path in result.link_paths]
    assert install_record["shortcut_paths"] == [str(path) for path in result.shortcut_paths]
    assert install_record["pipx_name"] is None
    assert install_record["source_removed"] is True


def test_install_metadata_keeps_multiple_records_per_repo(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    first = _downloaded_tag_path(app_dir, "v1.0.0", "tool.zip")
    second = _downloaded_tag_path(app_dir, "v2.0.0", "tool.zip")
    _zip_archive(first, {"tool/bin/run": b"run"})
    _zip_archive(second, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    install(first)
    install(second)

    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    installs = metadata["repos"]["github/apple/swift-protobuf"]["installs"]
    assert [record["tag"] for record in installs] == ["v1.0.0", "v2.0.0"]
    assert installs[0]["id"] != installs[1]["id"]


def test_list_apps_empty_when_app_dir_and_metadata_missing(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = list_apps()

    assert result.app_dir == app_dir
    assert result.installed_only is False
    assert result.providers == ()
    assert not app_dir.exists()


def test_list_apps_collapses_tag_directory_to_one_download_item(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    archive_path.write_bytes(b"archive")
    extracted = archive_path.parent / "bin"
    extracted.mkdir()
    (extracted / "tool").write_bytes(b"run")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = list_apps()

    tag = result.providers[0].owners[0].repos[0].tags[0]
    assert tag.name == "v1.0.0"
    assert tag.path == archive_path.parent
    assert tag.items[0].name == "v1.0.0"
    assert tag.items[0].kind == "mixed"
    assert tag.items[0].installed is False
    assert tag.items[0].content_counts == {"archive": 1, "directory": 1}
    assert len(tag.items) == 1


def test_list_apps_ignores_interrupted_downloads(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    archive_path.write_bytes(b"archive")
    archive_path.with_name("other.tar.gz.part").write_bytes(b"half")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    tag = list_apps().providers[0].owners[0].repos[0].tags[0]

    assert tag.items[0].content_counts == {"archive": 1}


def test_list_apps_overlays_installed_records(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    destination = _write_install_record(app_dir, install_id="installed-1")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = list_apps()

    tag = result.providers[0].owners[0].repos[0].tags[0]
    downloaded, installed = tag.items
    assert downloaded.installed is False
    assert installed.installed is True
    assert installed.install_id == "installed-1"
    assert installed.kind == "archive"
    assert installed.path == destination
    assert installed.missing is False


def test_list_apps_installed_only_includes_missing_metadata_records(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    destination = _write_install_record(app_dir, install_id="missing-1")
    rmtree(destination)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = list_apps(installed=True)

    tag = result.providers[0].owners[0].repos[0].tags[0]
    assert result.installed_only is True
    assert len(tag.items) == 1
    assert tag.items[0].installed is True
    assert tag.items[0].missing is True
    assert tag.items[0].install_id == "missing-1"


def test_list_apps_shows_multiple_installs_under_one_tag(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _write_install_record(app_dir, install_id="first")
    _write_install_record(app_dir, install_id="second")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = list_apps(installed=True)

    tag = result.providers[0].owners[0].repos[0].tags[0]
    assert [item.install_id for item in tag.items] == ["first", "second"]
    assert all(item.installed for item in tag.items)


def test_list_apps_ignores_directories_outside_provider_layout(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _downloaded_path(app_dir, "tool.zip").write_bytes(b"zip")
    (app_dir / "bin").mkdir()
    (app_dir / "ventoy" / "ventoy-1.1.18" / "boot").mkdir(parents=True)
    (app_dir / "apple" / "swift-protobuf" / "v0.9.0").mkdir(parents=True)
    (app_dir / "tool.AppImage").write_bytes(b"app")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = list_apps()

    assert [provider.name for provider in result.providers] == ["github"]
    [owner] = result.providers[0].owners
    assert (owner.name, owner.repos[0].name, owner.repos[0].tags[0].name) == ("apple", "swift-protobuf", "v1.0.0")


def test_same_repository_on_two_providers_is_kept_apart(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    conf = _Conf(app_dir, **{"corp.url": "https://git.corp.test", "corp.provider": "gitea"})
    monkeypatch.setattr(utils, "CONF", conf)
    monkeypatch.setattr(remotes, "CONF", conf)
    sources = []
    for provider in ("github", "corp"):
        path = app_dir / provider / "apple" / "swift-protobuf" / "v1.0.0" / "tool.zip"
        path.parent.mkdir(parents=True)
        _zip_archive(path, {"tool/bin/run": provider.encode()})
        sources.append(path)

    for path in sources:
        install(path, no_links=True)

    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    assert sorted(metadata["repos"]) == ["corp/apple/swift-protobuf", "github/apple/swift-protobuf"]
    assert (app_dir / "corp" / "apple" / "swift-protobuf" / "v1.0.0" / "bin" / "run").read_bytes() == b"corp"
    assert [provider.name for provider in list_apps().providers] == ["corp", "github"]
    with pytest.raises(ValueError, match="corp/apple/swift-protobuf, github/apple/swift-protobuf"):
        uninstall("apple/swift-protobuf")
    with pytest.raises(ValueError, match="ambiguous"):
        uninstall("swift-protobuf")
    removed = uninstall("corp/apple/swift-protobuf")
    assert removed.provider == "corp"
    assert uninstall("apple/swift-protobuf").provider == "github"


def test_install_rejects_previous_layout_source(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = app_dir / "apple" / "swift-protobuf" / "v1.0.0" / "tool.zip"
    path.parent.mkdir(parents=True)
    _zip_archive(path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match=r"APP_DIR/PROVIDER/OWNER/REPO/TAG/FILENAME.*--untrusted --from"):
        install(path)


def test_untrusted_install_requires_known_provider(monkeypatch, tmp_path) -> None:
    path = tmp_path / "tool.zip"
    _zip_archive(path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(tmp_path / "apps"))

    with pytest.raises(ValueError, match="Unknown provider: bitbucket"):
        install(path, untrusted=True, provider="bitbucket", owner="o", repo="r", tag="v1")


def test_relative_source_is_recorded_absolute_and_uninstalls_from_elsewhere(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "Tool.AppImage")
    path.write_bytes(b"app")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.chdir(tmp_path)

    install(Path("apps/github/apple/swift-protobuf/v1.0.0/Tool.AppImage"), no_links=True)

    [record] = yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"]["github/apple/swift-protobuf"]["installs"]
    destination = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0"
    assert record["source_path"] == str(path)
    assert record["destination"] == str(destination)
    assert record["executable_paths"] == [str(path)]
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.chdir(other)
    uninstall("github/apple/swift-protobuf")
    assert not destination.exists()


def test_unknown_metadata_version_fails_naming_file(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    app_dir.mkdir()
    (app_dir / "installs.yaml").write_text(yaml.safe_dump({"version": 99, "repos": {}}))
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match=r"installs\.yaml uses format version 99"):
        list_apps(installed=True)


def test_earlier_metadata_file_is_left_untouched(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    app_dir.mkdir()
    earlier = yaml.safe_dump({"version": 1, "repos": {"laurent22/joplin": {"installs": [{"id": "x"}]}}})
    (app_dir / ".gtr").write_text(earlier)
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    assert list_apps(installed=True).providers == ()
    install(archive_path, no_links=True)

    assert (app_dir / ".gtr").read_text() == earlier
    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    assert list(metadata["repos"]) == ["github/apple/swift-protobuf"]


def test_install_zip_creates_explicit_shortcut_and_bin_link(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    home = tmp_path / "home"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/run": b"#!/bin/sh\nexit 0\n"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(utils.sys, "platform", "linux")

    result = install(
        archive_path,
        links=(("Toolbox", "bin/run"),),
    )

    executable = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "bin" / "run"
    link = tmp_path / "bin" / "Toolbox"
    shortcut = home / ".local" / "share" / "applications" / "gitnest-Toolbox.desktop"
    assert result.executable_paths == (executable,)
    assert result.link_paths == (link,)
    assert result.shortcut_paths == (shortcut,)
    assert link.is_symlink()
    assert os.readlink(link) == str(executable)
    assert link.resolve() == executable
    assert "Name=Toolbox" in shortcut.read_text()
    assert executable.stat().st_mode & 0o111


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_uninstall_removes_launchers_destination_and_metadata(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    link = tmp_path / "bin" / "Toolbox"
    shortcut = tmp_path / "home" / ".local" / "share" / "applications" / "gitnest-Toolbox.desktop"
    destination = _write_install_record(
        app_dir,
        link_paths=(link,),
        shortcut_paths=(shortcut,),
    )
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = uninstall("swift-protobuf")

    assert result.owner == "apple"
    assert result.repo == "swift-protobuf"
    [removed] = result.removed
    assert removed.install_id == "install-1"
    assert removed.removed_paths == (link, shortcut, destination)
    assert removed.metadata_removed is True
    assert result.promoted is None
    assert not link.exists()
    assert not shortcut.exists()
    assert not destination.exists()
    assert yaml.safe_load((app_dir / "installs.yaml").read_text()) == {"version": 2, "repos": {}}


def test_uninstall_keep_source_keeps_destination_files(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    link = tmp_path / "bin" / "Toolbox"
    destination = _write_install_record(app_dir, link_paths=(link,))
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = uninstall("apple/swift-protobuf", keep_source=True)

    assert result.removed[0].removed_paths == (link,)
    assert result.removed[0].kept_paths == (destination,)
    assert destination.exists()
    assert not link.exists()
    assert yaml.safe_load((app_dir / "installs.yaml").read_text()) == {"version": 2, "repos": {}}


def test_uninstall_of_several_versions_needs_yes(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _write_install_record(app_dir, tag="v1.0.0", install_id="first")
    _write_install_record(app_dir, tag="v2.0.0", install_id="second")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    # Even on a terminal the library never asks; the CLI does.
    monkeypatch.setattr("sys.stdin", _TTY(""))

    with pytest.raises(ValueError, match=r"2 installed versions .*\(v1.0.0, v2.0.0\).*-y/--yes"):
        uninstall("swift-protobuf")

    assert (app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0").exists()
    assert (app_dir / "github" / "apple" / "swift-protobuf" / "v2.0.0").exists()
    assert len(_records(app_dir)) == 2


def test_uninstall_with_yes_removes_every_version(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    link = tmp_path / "bin" / "tool"
    first = _write_install_record(app_dir, tag="v1.0.0", install_id="first", link_paths=(link,))
    second = _write_install_record(app_dir, tag="v2.0.0", install_id="second")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = uninstall("swift-protobuf", yes=True)

    # Inactive versions go first, the active one last, and nothing is promoted.
    assert [item.tag for item in result.removed] == ["v2.0.0", "v1.0.0"]
    assert result.promoted is None
    assert not first.exists()
    assert not second.exists()
    assert not link.is_symlink()
    assert yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"] == {}


def test_uninstall_stops_at_the_first_failure_and_names_removed_versions(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _write_install_record(app_dir, tag="v1.0.0", install_id="first")
    _write_install_record(app_dir, tag="v2.0.0", install_id="second", kind="pipx", pipx_name="tool")
    monkeypatch.setattr(utils.subprocess, "Popen", lambda command, **kwargs: _OutputProcess(pid=1, exit_code=1, stderr="locked\n"))
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(RuntimeError, match="pipx uninstall tool") as excinfo:
        uninstall("swift-protobuf", yes=True)

    assert "Already uninstalled: v1.0.0" in getattr(excinfo.value, "__notes__", [])
    assert [record["tag"] for record in _records(app_dir)] == ["v2.0.0"]


def test_uninstall_selectors_must_match_same_record(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _write_install_record(app_dir, tag="v1.0.0", install_id="first")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="No install record matches"):
        uninstall("swift-protobuf", tag="v2.0.0", install_id="first")


def test_uninstall_by_tag_and_id(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    first = _write_install_record(app_dir, tag="v1.0.0", install_id="first")
    second = _write_install_record(app_dir, tag="v2.0.0", install_id="second")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = uninstall("swift-protobuf", tag="v2.0.0", install_id="second")

    assert result.removed[0].install_id == "second"
    assert first.exists()
    assert not second.exists()


def test_uninstall_blocks_shared_tag_directory(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    destination = _write_install_record(app_dir, tag="v1.0.0", install_id="first")
    _write_install_record(app_dir, tag="v1.0.0", install_id="second")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="shared tag directory"):
        uninstall("swift-protobuf", install_id="first")

    assert destination.exists()
    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    assert len(metadata["repos"]["github/apple/swift-protobuf"]["installs"]) == 2


def test_uninstall_runs_pipx_first_and_keeps_everything_on_failure(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    link = tmp_path / "bin" / "tool"
    destination = _write_install_record(
        app_dir,
        install_id="pipx-record",
        kind="pipx",
        pipx_name="tool",
        link_paths=(link,),
    )
    called: dict[str, object] = {}

    def popen(command: list[str], **kwargs: object) -> _OutputProcess:
        called["command"] = command
        called["kwargs"] = kwargs
        return _OutputProcess(pid=222, exit_code=1, stderr="venv is locked\n")

    monkeypatch.setattr(utils.subprocess, "Popen", popen)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(RuntimeError, match="pipx uninstall tool exited with code 1; nothing was removed: venv is locked"):
        uninstall("swift-protobuf")

    assert called == {
        "command": [sys.executable, "-m", "pipx", "uninstall", "tool"],
        "kwargs": {"stdout": utils.subprocess.PIPE, "stderr": utils.subprocess.PIPE, "text": True},
    }
    assert destination.exists()
    assert link.is_symlink()
    assert len(_records(app_dir)) == 1


def test_uninstall_treats_a_missing_pipx_app_as_removed(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    destination = _write_install_record(app_dir, install_id="pipx-record", kind="pipx", pipx_name="tool")
    monkeypatch.setattr(
        utils.subprocess,
        "Popen",
        lambda command, **kwargs: _OutputProcess(pid=222, exit_code=1, stderr="Nothing to uninstall for tool\n"),
    )
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    [result] = uninstall("swift-protobuf").removed

    assert result.pipx_name == "tool"
    assert result.pipx_process_id == 222
    assert result.pipx_exit_code == 1
    assert result.notes == ("pipx app tool was already uninstalled.",)
    assert not destination.exists()
    assert yaml.safe_load((app_dir / "installs.yaml").read_text()) == {"version": 2, "repos": {}}


def test_uninstall_windows_installer_removes_source_only_and_notes_manual_uninstall(
    monkeypatch,
    tmp_path,
) -> None:
    app_dir = tmp_path / "apps"
    destination = _write_install_record(app_dir, kind="windows_installer")
    source_path = destination / "tool.zip"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    [result] = uninstall("swift-protobuf").removed

    assert result.removed_paths == (source_path,)
    assert destination.exists()
    assert not source_path.exists()
    assert result.notes == ("gitnest does not run uninstallers: remove swift-protobuf from Windows Settings > Apps.",)


def test_update_keeps_the_old_version_and_moves_its_launchers(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    home = tmp_path / "home"
    old_link = tmp_path / "bin" / "Toolbox"
    old_destination = _write_install_record(app_dir, link_paths=(old_link,))
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "tool.zip")
    _zip_archive(new_archive, {"tool/bin/tool": b"#!/bin/sh\nexit 0\n"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    # Interactive, but reused launcher names ask nothing: an empty stdin would raise EOFError.
    monkeypatch.setattr("sys.stdin", _TTY(""))

    result = update(new_archive)

    new_destination = app_dir / "github" / "apple" / "swift-protobuf" / "v2.0.0"
    assert result.new_tag == "v2.0.0"
    assert result.switch is not None
    assert (result.switch.previous_tag, result.switch.tag) == ("v1.0.0", "v2.0.0")
    assert result.switch.link_paths == (old_link,)
    assert result.removed == ()
    assert old_destination.joinpath("bin", "tool").exists()
    assert (new_destination / "bin" / "tool").exists()
    assert old_link.is_symlink()
    assert old_link.resolve() == new_destination / "bin" / "tool"
    assert not new_archive.exists()
    old, new = _records(app_dir)
    assert (old["tag"], old["link_paths"], old["executable_paths"]) == ("v1.0.0", [], [])
    assert (new["tag"], new["link_paths"]) == ("v2.0.0", [str(old_link)])
    assert (new["keep_source"], new["source_removed"]) == (False, True)


def test_install_update_delegates_to_update(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    old_destination = _write_install_record(app_dir)
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "tool.zip")
    _zip_archive(new_archive, {"tool/bin/tool": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(new_archive, update=True)

    assert old_destination.exists()
    assert result.new_tag == "v2.0.0"


def test_update_untrusted_archive_uses_new_tag_context(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    old_destination = _write_install_record(app_dir)
    new_archive = tmp_path / "tool.zip"
    _zip_archive(new_archive, {"tool/bin/tool": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = update(
        new_archive,
        untrusted=True,
        provider="github",
        owner="apple",
        repo="swift-protobuf",
        tag="v1.0.0",
        new_tag="v2.0.0",
    )

    new_destination = app_dir / "github" / "apple" / "swift-protobuf" / "v2.0.0"
    assert result.new_tag == "v2.0.0"
    assert old_destination.exists()
    assert (new_destination / "bin" / "tool").exists()
    assert not new_archive.exists()


def test_update_keep_source_keeps_old_destination_and_new_source(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    old_destination = _write_install_record(app_dir)
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "tool.zip")
    _zip_archive(new_archive, {"tool/bin/tool": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    update(new_archive, keep_source=True)

    assert old_destination.exists()
    assert new_archive.exists()
    assert (new_archive.parent / "bin" / "tool").exists()


def test_update_fails_when_target_tag_is_already_installed(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    old_destination = _write_install_record(app_dir, tag="v1.0.0", install_id="old")
    target_destination = _write_install_record(app_dir, tag="v2.0.0", install_id="target")
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "new.zip")
    _zip_archive(new_archive, {"tool/bin/tool": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="already installed"):
        update(new_archive, tag="v1.0.0")

    assert old_destination.exists()
    assert target_destination.exists()


def test_update_uses_selectors_for_old_record(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    first = _write_install_record(app_dir, tag="v1.0.0", install_id="first")
    second = _write_install_record(app_dir, tag="v1.1.0", install_id="second")
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "tool.zip")
    _zip_archive(new_archive, {"tool/bin/tool": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = update(new_archive, tag="v1.1.0", install_id="second")

    assert result.new_tag == "v2.0.0"
    assert first.exists()
    assert second.exists()
    assert [record["tag"] for record in _records(app_dir)] == ["v1.0.0", "v1.1.0", "v2.0.0"]


def test_update_moves_the_active_versions_launchers_by_default(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    link = tmp_path / "bin" / "tool"
    _write_install_record(app_dir, tag="v1.0.0", install_id="first", link_paths=(link,))
    _write_install_record(app_dir, tag="v1.1.0", install_id="second", installed_at="2026-08-01T00:00:00+00:00")
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "tool.zip")
    _zip_archive(new_archive, {"tool/bin/tool": b"run"})
    _linux_launcher_env(monkeypatch, app_dir)

    result = update(new_archive)

    assert result.switch is not None
    assert (result.switch.previous_install_id, result.switch.tag) == ("first", "v2.0.0")
    assert link.resolve() == app_dir / "github" / "apple" / "swift-protobuf" / "v2.0.0" / "bin" / "tool"


def test_update_with_several_records_of_one_tag_needs_an_id(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _write_install_record(app_dir, tag="v1.0.0", install_id="first", source_name="a.zip")
    _write_install_record(app_dir, tag="v1.0.0", install_id="second", source_name="b.zip")
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "tool.zip")
    _zip_archive(new_archive, {"tool/bin/tool": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="Multiple install records match"):
        update(new_archive, tag="v1.0.0")


def test_update_explicit_links_replace_inferred_links(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    home = tmp_path / "home"
    old_link = tmp_path / "bin" / "Toolbox"
    _write_install_record(app_dir, link_paths=(old_link,))
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "tool.zip")
    _zip_archive(new_archive, {"tool/bin/tool": b"#!/bin/sh\nexit 0\n"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(utils.sys, "platform", "linux")

    result = update(new_archive, links=(("Other", "bin/tool"),))

    new_link = tmp_path / "bin" / "Other"
    assert result.switch is not None
    assert result.switch.link_paths == (new_link,)
    assert not old_link.exists()
    assert new_link.is_symlink()


@pytest.mark.parametrize("recorded_venv", [True, False])
def test_uninstall_wheel_says_how_to_remove_the_package(monkeypatch, tmp_path, recorded_venv) -> None:
    app_dir = tmp_path / "apps"
    destination = _write_install_record(app_dir, kind="python_wheel", source_name="my_tool-1.0-py3-none-any.whl")
    venv = tmp_path / "venv"
    if recorded_venv:
        metadata_path = app_dir / "installs.yaml"
        metadata = yaml.safe_load(metadata_path.read_text())
        metadata["repos"]["github/apple/swift-protobuf"]["installs"][0]["venv"] = str(venv)
        metadata_path.write_text(yaml.safe_dump(metadata))
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils.sys, "platform", "linux")

    [result] = uninstall("swift-protobuf").removed

    where = f" in {venv}. Remove it with {venv / 'bin' / 'python'}" if recorded_venv else ". Remove it with VENV/bin/python"
    assert result.notes == (
        (
            f"gitnest does not remove packages from virtual environments: my-tool is still installed{where} "
            "-m pip uninstall my-tool."
        ),
    )
    assert not destination.exists()
    assert yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"] == {}


def test_install_refuses_a_file_for_another_platform_unless_ignored(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool-aarch64-apple-darwin.tar.gz")
    _tar_archive(archive_path, {"tool/bin/tool": b"mach-o"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match=r"built for macos, not for this machine \(linux/x86_64 \(gnu\)\).*--ignore-platform"):
        install(archive_path)

    assert [path.name for path in archive_path.parent.iterdir()] == [archive_path.name]
    assert not (app_dir / "installs.yaml").exists()

    result = install(archive_path, no_links=True, ignore_platform=True)

    assert result.kind == "archive"
    assert len(_records(app_dir)) == 1


def test_update_refuses_a_foreign_source_before_uninstalling(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    old_destination = _write_install_record(app_dir)
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "tool-x86_64-pc-windows-msvc.zip")
    _zip_archive(new_archive, {"tool/tool.exe": b"MZ"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="built for windows"):
        update(new_archive)

    assert old_destination.exists()
    assert [record["id"] for record in _records(app_dir)] == ["install-1"]


@pytest.mark.parametrize(
    ("old_name", "old_suffix", "install_args", "installed"),
    [
        # Without a suffix the app name must not become one (pipx would install "tooltool").
        ("tool", None, [], "tool 2.0.0"),
        ("toolx", "x", ["--suffix", "x"], "tool 2.0.0 (toolx)"),
    ],
)
def test_update_reuses_old_pipx_suffix(monkeypatch, tmp_path, old_name, old_suffix, install_args, installed) -> None:
    app_dir = tmp_path / "apps"
    _write_install_record(app_dir, install_id="pipx-old", kind="pipx", pipx_name=old_name, pipx_suffix=old_suffix)
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "tool.zip")
    new_archive.write_bytes(b"archive")
    calls: list[list[str]] = []

    def popen(command: list[str], **kwargs: object) -> _OutputProcess:
        calls.append(command)
        stdout = f"installed package {installed}, installed using Python 3.12\n" if "install" in command else ""
        return _OutputProcess(pid=123 + len(calls), exit_code=0, stdout=stdout)

    monkeypatch.setattr(utils.subprocess, "Popen", popen)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = update(new_archive)

    assert calls == [
        [sys.executable, "-m", "pipx", "uninstall", old_name],
        [sys.executable, "-m", "pipx", "install", *install_args, str(new_archive)],
    ]
    assert result.install.kind == "pipx"
    assert (result.install.pipx_name, result.install.pipx_suffix) == (old_name, old_suffix)
    [record] = _records(app_dir)
    assert (record["pipx_name"], record["pipx_suffix"]) == (old_name, old_suffix)


def test_update_rejects_unsupported_wheel_without_pipx(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    old_destination = _write_install_record(app_dir)
    wheel = _downloaded_tag_path(app_dir, "v2.0.0", "tool-1.0.0-py3-none-any.whl")
    wheel.write_bytes(b"wheel")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="Unsupported update source"):
        update(wheel)

    assert old_destination.exists()


def test_install_zip_prompts_for_detected_executables(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    home = tmp_path / "home"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(
        archive_path,
        {
            "tool/tools/install.sh": b"#!/bin/sh\nexit 0\n",
            "tool/myapp": b"#!/bin/sh\nexit 0\n",
        },
    )
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setattr("sys.stdin", _TTY("2\n\n"))

    result = install(archive_path)

    executable = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "myapp"
    assert result.executable_paths == (executable,)
    assert result.link_paths == (tmp_path / "bin" / "swift-protobuf",)


def _two_tool_zip(monkeypatch, tmp_path, answers: str) -> tuple[Path, Path]:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/rg": b"#!/bin/sh\nexit 0\n", "tool/bin/rgx": b"#!/bin/sh\nexit 0\n"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setattr("sys.stdin", _TTY(answers))
    return archive_path, archive_path.parent / "bin"


def test_launcher_name_question_accepts_proposal(monkeypatch, tmp_path, capsys) -> None:
    archive_path, _bin_path = _two_tool_zip(monkeypatch, tmp_path, "1\n\n")

    result = install(archive_path)

    assert result.link_paths == (tmp_path / "bin" / "swift-protobuf",)
    assert "Launcher name for bin/rg [swift-protobuf]:" in capsys.readouterr().err


def test_launcher_name_question_uses_typed_name_for_launcher_and_shortcut(monkeypatch, tmp_path) -> None:
    archive_path, bin_path = _two_tool_zip(monkeypatch, tmp_path, "1\nrg\n")

    result = install(archive_path)

    assert result.link_paths == (tmp_path / "bin" / "rg",)
    assert result.shortcut_paths == (_desktop_path(tmp_path, "rg"),)
    assert os.readlink(tmp_path / "bin" / "rg") == str(bin_path / "rg")


def test_launcher_name_question_proposes_names_per_executable(monkeypatch, tmp_path, capsys) -> None:
    archive_path, _bin_path = _two_tool_zip(monkeypatch, tmp_path, "1 2\n\n\n")

    result = install(archive_path)

    err = capsys.readouterr().err
    assert "[swift-protobuf-rg]" in err
    assert "[swift-protobuf-rgx]" in err
    assert result.link_paths == (tmp_path / "bin" / "swift-protobuf-rg", tmp_path / "bin" / "swift-protobuf-rgx")


def test_launcher_name_question_asks_again_for_unusable_names(monkeypatch, tmp_path, capsys) -> None:
    archive_path, _bin_path = _two_tool_zip(monkeypatch, tmp_path, "1 2\na/b\ntaken\nrg\nrg\nrgx\n")
    taken = tmp_path / "bin" / "taken"
    taken.parent.mkdir(parents=True)
    taken.write_text("another tool")

    result = install(archive_path)

    err = " ".join(capsys.readouterr().err.split())
    assert "'a/b' is not a valid launcher name" in err
    assert f"Launcher name taken is taken: {taken} already exists." in err
    assert "Launcher name rg is already chosen for another executable." in err
    assert result.link_paths == (tmp_path / "bin" / "rg", tmp_path / "bin" / "rgx")
    assert taken.read_text() == "another tool"


def test_explicit_links_ask_no_question(monkeypatch, tmp_path, capsys) -> None:
    archive_path, _bin_path = _two_tool_zip(monkeypatch, tmp_path, "")

    result = install(archive_path, links=(("tool", "bin/rg"),))

    assert result.link_paths == (tmp_path / "bin" / "tool",)
    assert "Launcher name" not in capsys.readouterr().err


def test_install_zip_skips_shortcut_when_noninteractive(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/run": b"#!/bin/sh\nexit 0\n"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(archive_path)

    assert result.executable_paths == ()
    assert result.link_paths == ()
    assert result.shortcut_paths == ()


def test_install_zip_no_links_skips_prompt(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/run": b"#!/bin/sh\nexit 0\n"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr("sys.stdin", _TTY("1\n"))

    result = install(archive_path, no_links=True)

    assert result.executable_paths == ()
    assert result.link_paths == ()
    assert result.shortcut_paths == ()


def test_install_untrusted_zip_uses_provided_repo_context(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = tmp_path / "tool.zip"
    _zip_archive(archive_path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(archive_path, untrusted=True, provider="github", owner="apple", repo="swift-protobuf", tag="v1.0.0")

    destination = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0"
    assert result.source_path == archive_path
    assert result.destination == destination
    assert result.extracted_paths == (destination / "bin" / "run",)
    assert result.source_removed is True
    assert not archive_path.exists()
    assert (destination / "bin" / "run").read_bytes() == b"run"


def test_install_untrusted_replaces_slashes_in_tag_directory(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = tmp_path / "tool.zip"
    _zip_archive(archive_path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(
        archive_path,
        untrusted=True,
        provider="github",
        owner="apple",
        repo="swift-protobuf",
        tag="release/v1.0.0",
    )

    assert result.destination == app_dir / "github" / "apple" / "swift-protobuf" / "release-v1.0.0"


def test_install_untrusted_requires_repo_context(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = tmp_path / "tool.zip"
    _zip_archive(archive_path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="owner, repo, and tag are required"):
        install(archive_path, untrusted=True, provider="github", owner="apple", repo="swift-protobuf")


def test_install_fails_if_target_exists(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    destination = archive_path.parent
    (destination / "bin").mkdir(parents=True)
    (destination / "bin" / "run").write_bytes(b"existing")
    _zip_archive(archive_path, {"tool/bin/run": b"new"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(FileExistsError, match=r"Install target already exists: .*run\. This tag may already be installed"):
        install(archive_path)

    assert archive_path.exists()
    assert (destination / "bin" / "run").read_bytes() == b"existing"


def test_install_rejects_zip_path_traversal(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "evil.zip")
    _zip_archive(archive_path, {"../evil.txt": b"evil"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="Unsafe archive member path"):
        install(archive_path)

    assert not (tmp_path / "evil.txt").exists()
    assert archive_path.exists()


def test_install_rejects_tar_links(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "evil.tar")
    with tarfile.open(archive_path, "w") as archive:
        info = tarfile.TarInfo("tool/link")
        info.type = tarfile.SYMTYPE
        info.linkname = "../outside"
        archive.addfile(info)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="Archive links are not supported"):
        install(archive_path)


def test_ensure_path_appends_to_detected_bashrc(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    home = tmp_path / "home"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setenv("PATH", "/usr/bin")

    result = utils.ensure_path()

    target = tmp_path / "bin"
    bashrc = home / ".bashrc"
    assert result.target_path == target
    assert result.changed is True
    assert result.already_configured is False
    assert result.method == "shell_file"
    assert result.modified_path == bashrc
    assert target.is_dir()
    assert f'export PATH="$PATH":{target}' in bashrc.read_text()


def test_ensure_path_skips_when_already_in_runtime_path(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    home = tmp_path / "home"
    target = tmp_path / "bin"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setenv("PATH", f"/usr/bin:{target}")

    result = utils.ensure_path()

    assert result.changed is False
    assert result.already_configured is True
    assert result.method == "environment"
    assert not (home / ".bashrc").exists()


def test_ensure_path_skips_when_detected_shell_file_already_contains_path(
    monkeypatch,
    tmp_path,
) -> None:
    app_dir = tmp_path / "apps"
    home = tmp_path / "home"
    target = tmp_path / "bin"
    zshrc = home / ".zshrc"
    zshrc.parent.mkdir(parents=True)
    zshrc.write_text(f"export PATH=\"$PATH\":{target}\n")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils.sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setenv("PATH", "/usr/bin")

    result = utils.ensure_path()

    assert result.changed is False
    assert result.already_configured is True
    assert result.method == "shell_file"
    assert zshrc.read_text().count(str(target)) == 1


def test_ensure_path_updates_windows_user_path_registry(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils.sys, "platform", "win32")
    monkeypatch.setenv("PATH", r"C:\Windows")

    class Key:
        def __enter__(self) -> Key:
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

    registry_data = {"Path": r"C:\Windows"}

    def query_value_ex(key: Key, name: str) -> tuple[str, int]:
        try:
            return registry_data[name], 1
        except KeyError as exc:
            raise OSError from exc

    def set_value_ex(key: Key, name: str, reserved: int, value_type: int, value: str) -> None:
        registry_data[name] = value
        registry_data["value_type"] = str(value_type)

    fake_winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        REG_EXPAND_SZ=2,
        REG_SZ=1,
        CreateKey=lambda root, path: Key(),
        QueryValueEx=query_value_ex,
        SetValueEx=set_value_ex,
    )
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    result = utils.ensure_path()

    assert result.changed is True
    assert result.method == "windows_registry"
    assert result.registry_key == r"HKEY_CURRENT_USER\Environment\Path"
    assert registry_data["Path"] == f"C:\\Windows;{tmp_path / 'bin'}"
    assert registry_data["value_type"] == "1"


def test_ensure_path_uses_powershell_profile_when_windows_registry_fails(
    monkeypatch,
    tmp_path,
) -> None:
    app_dir = tmp_path / "apps"
    home = tmp_path / "home"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils.sys, "platform", "win32")
    monkeypatch.setenv("PATH", r"C:\Windows")
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delitem(sys.modules, "winreg", raising=False)

    result = utils.ensure_path()

    profile = home / "Documents" / "WindowsPowerShell" / "Microsoft.PowerShell_profile.ps1"
    assert result.changed is True
    assert result.method == "powershell_profile"
    assert result.modified_path == profile
    assert str(tmp_path / "bin") in profile.read_text()


class _Process:
    def __init__(self, pid: int, exit_code: int) -> None:
        self.pid = pid
        self.exit_code = exit_code

    def wait(self) -> int:
        return self.exit_code


class _OutputProcess:
    def __init__(self, pid: int, exit_code: int, stdout: str = "", stderr: str = "") -> None:
        self.pid = pid
        self.returncode = exit_code
        self.stdout = stdout
        self.stderr = stderr

    def communicate(self) -> tuple[str, str]:
        return self.stdout, self.stderr


def test_install_classifies_exe_as_standalone_executable(monkeypatch, tmp_path) -> None:
    _pin_host(monkeypatch, "windows")
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool.exe")
    path.write_bytes(b"exe")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path)

    assert result.kind == "windows_executable"
    assert result.executable_paths == (path,)
    assert result.source_removed is False
    assert path.exists()


def test_install_untrusted_standalone_exe_moves_to_repo_tag_directory(monkeypatch, tmp_path) -> None:
    _pin_host(monkeypatch, "windows")
    app_dir = tmp_path / "apps"
    path = tmp_path / "tool.exe"
    path.write_bytes(b"exe")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path, untrusted=True, provider="github", owner="apple", repo="swift-protobuf", tag="v1.0.0")
    installed_path = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "tool.exe"

    assert result.kind == "windows_executable"
    assert result.destination == installed_path.parent
    assert result.executable_paths == (installed_path,)
    assert result.source_removed is True
    assert not path.exists()
    assert installed_path.read_bytes() == b"exe"


def test_install_untrusted_standalone_exe_creates_windows_wrappers(monkeypatch, tmp_path) -> None:
    _pin_host(monkeypatch, "windows")
    app_dir = tmp_path / "apps"
    appdata = tmp_path / "appdata"
    path = tmp_path / "tool.exe"
    path.write_bytes(b"exe")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(appdata))

    result = install(
        path,
        untrusted=True,
        provider="github",
        owner="apple",
        repo="swift-protobuf",
        tag="v1.0.0",
        links=(("Toolbox", "tool.exe"),),
    )

    installed_path = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "tool.exe"
    link = tmp_path / "bin" / "Toolbox.cmd"
    shortcut = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "gitnest" / "Toolbox.cmd"
    assert result.executable_paths == (installed_path,)
    assert result.link_paths == (link,)
    assert result.shortcut_paths == (shortcut,)
    assert f'"{installed_path}" %*' in link.read_text()
    assert f'"{installed_path}" %*' in shortcut.read_text()


def test_install_appimage_marks_downloaded_file_executable(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "Tool.AppImage")
    path.write_bytes(b"appimage")
    path.chmod(0o600)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path)

    assert result.kind == "appimage"
    assert result.source_path == path
    assert result.destination == path.parent
    assert result.extracted_paths == (path,)
    assert result.executable_paths == (path,)
    assert result.source_removed is False
    assert path.exists()
    assert path.stat().st_mode & 0o111


def test_install_appimage_bin_link_uses_absolute_target(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    home = tmp_path / "home"
    path = _downloaded_path(app_dir, "Tool.AppImage")
    path.write_bytes(b"appimage")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(utils.sys, "platform", "linux")

    result = install(path, links=(("Toolbox", "Tool.AppImage"),))

    link = tmp_path / "bin" / "Toolbox"
    assert result.executable_paths == (path,)
    assert result.link_paths == (link,)
    assert link.is_symlink()
    assert os.readlink(link) == str(path)


def test_install_appimage_bin_link_resolves_relative_app_dir(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    app_dir = Path("apps")
    path = _downloaded_path(app_dir, "Tool.AppImage")
    path.write_bytes(b"appimage")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(utils.sys, "platform", "linux")

    result = install(path, links=(("Toolbox", "Tool.AppImage"),))

    link = tmp_path / "bin" / "Toolbox"
    expected = (tmp_path / path).resolve(strict=False)
    assert result.executable_paths == (expected,)
    assert link.is_symlink()
    assert os.readlink(link) == str(expected)


def test_install_untrusted_appimage_moves_to_repo_tag_directory(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = tmp_path / "Tool.AppImage"
    path.write_bytes(b"appimage")
    path.chmod(0o600)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path, untrusted=True, provider="github", owner="apple", repo="swift-protobuf", tag="v1.0.0")
    installed_path = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "Tool.AppImage"

    assert result.destination == installed_path.parent
    assert result.extracted_paths == (installed_path,)
    assert result.executable_paths == (installed_path,)
    assert result.source_removed is True
    assert not path.exists()
    assert installed_path.exists()
    assert installed_path.stat().st_mode & 0o111


def test_direct_provider_install_update_list_and_uninstall(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    first = tmp_path / "tool-1.2.AppImage"
    first.write_bytes(b"appimage")

    installed = install(first, untrusted=True, provider="direct", owner="acme", repo="tool", tag="1.2", no_links=True)

    old_destination = app_dir.joinpath("direct", "acme", "tool", "1.2")
    assert installed.destination == old_destination
    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    assert list(metadata["repos"]) == ["direct/acme/tool"]
    assert metadata["repos"]["direct/acme/tool"]["installs"][0]["provider"] == "direct"

    listing = list_apps()
    assert [provider.name for provider in listing.providers] == ["direct"]
    repo = listing.providers[0].owners[0].repos[0]
    assert (listing.providers[0].owners[0].name, repo.name, repo.tags[0].name) == ("acme", "tool", "1.2")

    second = tmp_path / "tool-1.3.AppImage"
    second.write_bytes(b"appimage-2")
    updated = update(second, untrusted=True, provider="direct", owner="acme", repo="tool", new_tag="1.3", no_links=True)

    new_destination = app_dir.joinpath("direct", "acme", "tool", "1.3")
    assert (updated.new_tag, updated.switch) == ("1.3", None)
    assert old_destination.exists()
    assert new_destination.joinpath("tool-1.3.AppImage").exists()

    removed = uninstall("tool", yes=True)

    assert [item.tag for item in removed.removed] == ["1.2", "1.3"]
    assert not old_destination.exists()
    assert not new_destination.exists()
    assert yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"] == {}


def _direct_records(app_dir: Path) -> list[dict]:
    return yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"]["direct/acme/tool"]["installs"]


def test_install_records_origin_and_update_never_inherits_it(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    origin = "https://sourceforge.net/projects/tool/files/tool-1.2.AppImage"
    first = tmp_path / "tool-1.2.AppImage"
    first.write_bytes(b"appimage")

    install(first, untrusted=True, provider="direct", owner="acme", repo="tool", tag="1.2", no_links=True, origin=origin)

    assert _direct_records(app_dir)[0]["origin"] == origin
    [item] = list_apps(installed=True).providers[0].owners[0].repos[0].tags[0].items
    assert item.origin == origin

    second = tmp_path / "tool-1.3.AppImage"
    second.write_bytes(b"appimage-2")
    update(second, untrusted=True, provider="direct", owner="acme", repo="tool", new_tag="1.3", no_links=True)

    record = _direct_records(app_dir)[-1]
    assert (record["tag"], record["origin"]) == ("1.3", None)

    third = tmp_path / "tool-1.4.AppImage"
    third.write_bytes(b"appimage-3")
    install(
        third, untrusted=True, provider="direct", owner="acme", repo="tool", no_links=True,
        update=True, new_tag="1.4", origin="USB stick",
    )

    record = _direct_records(app_dir)[-1]
    assert (record["tag"], record["origin"]) == ("1.4", "USB stick")


def test_trusted_install_records_origin(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive, {"tool/bin/tool": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    install(archive, no_links=True, origin="sourceforge")

    assert _records(app_dir)[0]["origin"] == "sourceforge"


@pytest.mark.parametrize("origin", ["", "   "])
def test_empty_origin_is_rejected_before_installing(monkeypatch, tmp_path, origin: str) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    path = tmp_path / "tool.AppImage"
    path.write_bytes(b"appimage")

    with pytest.raises(ValueError, match="origin cannot be empty"):
        install(path, untrusted=True, provider="direct", owner="acme", repo="tool", tag="1.2", origin=origin)

    assert path.exists()
    assert not app_dir.exists()


def test_records_without_origin_list_as_none(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _write_install_record(app_dir)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    [item] = list_apps(installed=True).providers[0].owners[0].repos[0].tags[0].items

    assert "origin" not in _records(app_dir)[0]
    assert item.origin is None


def test_trusted_install_from_direct_directory(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive = app_dir.joinpath("direct", "acme", "tool", "1.4", "tool.zip")
    archive.parent.mkdir(parents=True)
    _zip_archive(archive, {"tool/bin/tool": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(archive, no_links=True)

    assert result.destination == archive.parent
    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    record = metadata["repos"]["direct/acme/tool"]["installs"][0]
    assert (record["provider"], record["owner"], record["repo"], record["tag"]) == ("direct", "acme", "tool", "1.4")


def _venv_root(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "pyvenv.cfg").write_text("home = /usr/bin\n")
    bin_dir = path / "bin"
    bin_dir.mkdir()
    python = bin_dir / "python"
    python.write_bytes(b"python")
    return path


def test_install_wheel_requires_venv(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool-1.0.0-py3-none-any.whl")
    path.write_bytes(b"wheel")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="--venv is required"):
        install(path)


def test_install_wheel_rejects_invalid_venv(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool-1.0.0-py3-none-any.whl")
    path.write_bytes(b"wheel")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="pyvenv.cfg"):
        install(path, venv=tmp_path / "venv")


def test_run_process_keeps_stdout_for_gitnest(capfd) -> None:
    # pip's progress must not end up in gitnest's stdout, where it would corrupt --yaml output.
    _process_id, exit_code = utils._run_process([sys.executable, "-c", "print('pip progress')"])

    out, err = capfd.readouterr()
    assert exit_code == 0
    assert out == ""
    assert "pip progress" in err


def test_install_wheel_runs_pip_and_deletes_on_success(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool-1.0.0-py3-none-any.whl")
    path.write_bytes(b"wheel")
    venv = _venv_root(tmp_path / "venv")
    called: dict[str, object] = {}

    def popen(command: list[str], **kwargs: object) -> _Process:
        called["command"] = command
        called["kwargs"] = kwargs
        return _Process(pid=321, exit_code=0)

    monkeypatch.setattr(utils.subprocess, "Popen", popen)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path, venv=venv)

    assert result.kind == "python_wheel"
    assert called == {
        "command": [str(venv / "bin" / "python"), "-m", "pip", "install", str(path)],
        "kwargs": {"stdout": utils.STDERR_FD},
    }
    assert result.venv == venv
    assert _records(app_dir)[0]["venv"] == str(venv)
    assert result.process_id == 321
    assert result.exit_code == 0
    assert result.source_removed is True
    assert not path.exists()


def test_install_wheel_keep_source_prevents_delete(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool-1.0.0-py3-none-any.whl")
    path.write_bytes(b"wheel")
    venv = _venv_root(tmp_path / "venv")
    monkeypatch.setattr(utils.subprocess, "Popen", lambda command, **kwargs: _Process(pid=321, exit_code=0))
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path, keep_source=True, venv=venv)

    assert result.keep_source is True
    assert result.source_removed is False
    assert path.exists()


def test_install_wheel_keeps_source_on_nonzero_exit(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool-1.0.0-py3-none-any.whl")
    path.write_bytes(b"wheel")
    venv = _venv_root(tmp_path / "venv")
    monkeypatch.setattr(utils.subprocess, "Popen", lambda command, **kwargs: _Process(pid=321, exit_code=1))
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(utils.InstallFailedError) as exc:
        install(path, venv=venv)

    result = exc.value.info
    assert result.kind == "python_wheel"
    assert result.exit_code == 1
    assert result.source_removed is False
    assert path.exists()
    assert "-m pip install" in str(exc.value) and "exited with code 1" in str(exc.value)
    assert f"The source was kept: {path}" in str(exc.value)
    assert not (app_dir / "installs.yaml").exists()


def test_install_pipx_archive_deletes_source_on_success(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool.tar.gz")
    path.write_bytes(b"archive")
    called: dict[str, object] = {}

    def popen(command: list[str], **kwargs: object) -> _OutputProcess:
        called["command"] = command
        called["kwargs"] = kwargs
        return _OutputProcess(pid=654, exit_code=0, stdout="installed package tool 1.0.0\n")

    monkeypatch.setattr(utils.subprocess, "Popen", popen)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path, pipx=True)

    assert result.kind == "pipx"
    assert called == {
        "command": [sys.executable, "-m", "pipx", "install", str(path)],
        "kwargs": {"stdout": utils.subprocess.PIPE, "stderr": utils.subprocess.PIPE, "text": True},
    }
    assert result.process_id == 654
    assert result.exit_code == 0
    assert result.pipx_name == "tool"
    assert result.source_removed is True
    assert not path.exists()
    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    assert metadata["repos"]["github/apple/swift-protobuf"]["installs"][0]["pipx_name"] == "tool"


def test_install_pipx_wheel_passes_suffix_and_records_app_name(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool-1.0.0-py3-none-any.whl")
    path.write_bytes(b"wheel")
    called: dict[str, object] = {}

    def popen(command: list[str], **kwargs: object) -> _OutputProcess:
        called["command"] = command
        called["kwargs"] = kwargs
        return _OutputProcess(
            pid=654, exit_code=0, stdout="installed package tool 1.0.0 (toolx), installed using Python 3.12\n"
        )

    monkeypatch.setattr(utils.subprocess, "Popen", popen)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path, pipx=True, pipx_suffix="x")

    assert result.kind == "pipx"
    assert called == {
        "command": [sys.executable, "-m", "pipx", "install", "--suffix", "x", str(path)],
        "kwargs": {"stdout": utils.subprocess.PIPE, "stderr": utils.subprocess.PIPE, "text": True},
    }
    # pipx uninstall needs the app name pipx reports, not the suffix.
    assert (result.pipx_name, result.pipx_suffix) == ("toolx", "x")
    [record] = _records(app_dir)
    assert (record["pipx_name"], record["pipx_suffix"]) == ("toolx", "x")
    assert result.source_removed is True
    assert not path.exists()


def test_install_pipx_runs_inside_a_spinner(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool-1.0.0-py3-none-any.whl")
    path.write_bytes(b"wheel")
    events: list[str] = []

    @contextmanager
    def spinner(description):
        events.append(f"start {description}")
        yield
        events.append("stop")

    def popen(command: list[str], **kwargs: object) -> _OutputProcess:
        events.append("pipx")
        return _OutputProcess(pid=1, exit_code=0, stdout="installed package tool 1.0.0\n")

    monkeypatch.setattr(utils.ui, "spinner", spinner)
    monkeypatch.setattr(utils.subprocess, "Popen", popen)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    install(path, pipx=True)

    assert events == [f"start Verifying {path.name}", "stop", f"start Running pipx install {path.name}", "pipx", "stop"]


def test_install_pipx_archive_keep_source_extracts_and_installs_directory(
    monkeypatch,
    tmp_path,
) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool.tar.gz")
    _tar_archive(path, {"tool/pyproject.toml": b"[project]\nname = 'tool'\n"})
    called: dict[str, object] = {}

    def popen(command: list[str], **kwargs: object) -> _OutputProcess:
        called["command"] = command
        called["kwargs"] = kwargs
        return _OutputProcess(pid=654, exit_code=0, stdout="installed package tool 1.0.0\n")

    monkeypatch.setattr(utils.subprocess, "Popen", popen)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path, keep_source=True, pipx=True)

    destination = path.parent
    assert result.kind == "pipx"
    assert called == {
        "command": [sys.executable, "-m", "pipx", "install", str(destination)],
        "kwargs": {"stdout": utils.subprocess.PIPE, "stderr": utils.subprocess.PIPE, "text": True},
    }
    assert result.extracted_paths == (destination / "pyproject.toml",)
    assert result.pipx_name == "tool"
    assert result.source_removed is False
    assert path.exists()
    assert (destination / "pyproject.toml").exists()


def test_install_pipx_keeps_source_on_nonzero_exit(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool.zip")
    path.write_bytes(b"archive")
    monkeypatch.setattr(
        utils.subprocess,
        "Popen",
        lambda command, **kwargs: _OutputProcess(pid=654, exit_code=1),
    )
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(utils.InstallFailedError, match=r"-m pipx install .* exited with code 1") as exc:
        install(path, pipx=True)

    result = exc.value.info
    assert result.kind == "pipx"
    assert result.exit_code == 1
    assert result.source_removed is False
    assert path.exists()
    assert not (app_dir / "installs.yaml").exists()


def test_install_pipx_requires_parseable_app_name(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool.zip")
    path.write_bytes(b"archive")
    monkeypatch.setattr(
        utils.subprocess,
        "Popen",
        lambda command, **kwargs: _OutputProcess(pid=654, exit_code=0, stdout="success\n"),
    )
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="Could not determine the pipx app name"):
        install(path, pipx=True)

    assert path.exists()
    assert not (app_dir / "installs.yaml").exists()


def test_install_pipx_rejects_an_app_pipx_already_has(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool-1.0.0-py3-none-any.whl")
    path.write_bytes(b"wheel")
    output = "'tool' (1.0.0) is already installed. Not\nmodifying existing installation in\n'/venvs/tool'.\n"
    monkeypatch.setattr(
        utils.subprocess,
        "Popen",
        lambda command, **kwargs: _OutputProcess(pid=654, exit_code=0, stdout=output),
    )
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="already installed.*--suffix"):
        install(path, pipx=True)

    assert path.exists()
    assert not (app_dir / "installs.yaml").exists()


@pytest.mark.parametrize("kind", ["tar", "zip"])
def test_archive_extraction_keeps_executable_bits(monkeypatch, tmp_path, kind) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, f"tool.{'tar.gz' if kind == 'tar' else 'zip'}")
    files = {"tool/bin/tool": b"\x7fELF binary", "tool/README.md": b"docs"}
    modes = {"tool/bin/tool": 0o755, "tool/README.md": 0o644}
    (_tar_archive if kind == "tar" else _zip_archive)(archive_path, files, modes)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setattr("sys.stdin", _TTY("1\n\n"))

    result = install(archive_path)

    destination = archive_path.parent
    binary = destination / "bin" / "tool"
    assert os.access(binary, os.X_OK)
    assert not os.access(destination / "README.md", os.X_OK)
    # A binary without a shebang is detected only through its execute bit.
    assert result.executable_paths == (binary,)


def test_install_pipx_rejects_unsupported_extension(monkeypatch, tmp_path) -> None:
    _pin_host(monkeypatch, "windows")
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool.exe")
    path.write_bytes(b"exe")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="Unsupported pipx install source"):
        install(path, pipx=True)


def test_install_rejects_outsourced_tools(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = tmp_path / "Tool.AppImage"
    path.write_bytes(b"tool")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="outside APP_DIR"):
        install(path)


def test_install_rejects_paths_without_download_layout(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    app_dir.mkdir()
    path = app_dir / "Tool.AppImage"
    path.write_bytes(b"tool")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="APP_DIR"):
        install(path)


def test_install_app_bundle_classifies_directory(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "Tool.app")
    path.mkdir()
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path)

    assert result.kind == "app_bundle"
    assert result.source_path == path
    assert result.destination == path.parent
    assert result.extracted_paths == (path,)
    assert result.source_removed is False


def test_install_rejects_unsupported_files(monkeypatch, tmp_path) -> None:
    _pin_host(monkeypatch, "macos")
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool.dmg")
    path.write_bytes(b"dmg")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="Unsupported install archive"):
        install(path)


# --- install_from_url -------------------------------------------------------

GITHUB_API = "https://api.github.com/repos/apple/swift-protobuf"
TARBALL = "tool-x86_64-unknown-linux-gnu.tar.gz"


def _tar_bytes(tmp_path: Path, files: dict[str, bytes]) -> bytes:
    build = tmp_path / "build"
    build.mkdir(exist_ok=True)
    archive = build / f"archive-{len(list(build.iterdir()))}.tar.gz"
    _tar_archive(archive, files)
    return archive.read_bytes()


def _release_json(tag: str, assets: dict[str, bytes]) -> dict[str, object]:
    return {
        "id": 1,
        "tag_name": tag,
        "name": tag,
        "url": f"{GITHUB_API}/releases/1",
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


def _serve_release(endpoint: str, tag: str, assets: dict[str, bytes]) -> None:
    responses.get(f"{GITHUB_API}/{endpoint}", json=_release_json(tag, assets), status=200)
    for name, content in assets.items():
        responses.get(f"{GITHUB_API}/releases/assets/{tag}/{name}", body=content, status=200)


def _url_env(monkeypatch, app_dir: Path) -> None:
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(remotes, "CONF", _Conf(app_dir))
    monkeypatch.setattr(platforms, "detect_platform", lambda: Platform("linux", "x86_64", "gnu"))
    monkeypatch.setattr(remotes, "host_package_kinds", lambda: frozenset())


def _download_calls() -> list[str]:
    return [call.request.url for call in responses.calls if call.request.url.startswith(f"{GITHUB_API}/releases/assets/")]


def _records(app_dir: Path) -> list[dict]:
    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    return metadata["repos"]["github/apple/swift-protobuf"]["installs"]


def _platform_assets(tmp_path: Path) -> dict[str, bytes]:
    return {
        "tool-x86_64-unknown-linux-gnu.tar.gz": _tar_bytes(tmp_path, {"tool/bin/gnu": b"gnu"}),
        "tool-x86_64-unknown-linux-musl.tar.gz": _tar_bytes(tmp_path, {"tool/bin/musl": b"musl"}),
        "tool-aarch64-apple-darwin.tar.gz": _tar_bytes(tmp_path, {"tool/bin/mac": b"mac"}),
    }


@responses.activate
def test_install_from_url_installs_latest_platform_asset(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release("releases/latest", "v1.0.0", _platform_assets(tmp_path))

    result = install_from_url("https://github.com/apple/swift-protobuf", no_links=True)

    destination = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0"
    assert result.download.filename == "tool-x86_64-unknown-linux-gnu.tar.gz"
    assert result.download.reused is False
    assert result.install is not None and result.update is None
    assert (destination / "bin" / "gnu").read_bytes() == b"gnu"
    assert not (destination / "tool-x86_64-unknown-linux-gnu.tar.gz").exists()
    [record] = _records(app_dir)
    assert record["selection"] == {
        "os": "linux",
        "arch": "x86_64",
        "libc": "gnu",
        "ext": None,
        "filters": [],
        "pattern": None,
        "source_url": "https://github.com/apple/swift-protobuf",
        "channel": "stable",
    }
    assert record["origin"] == "https://example.test/v1.0.0/tool-x86_64-unknown-linux-gnu.tar.gz"
    [item] = list_apps(installed=True).providers[0].owners[0].repos[0].tags[0].items
    assert item.selection == record["selection"]
    assert item.origin == record["origin"]


@responses.activate
def test_install_from_url_installs_specific_release_tag(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release("releases/tags/v1.2.0", "v1.2.0", _platform_assets(tmp_path))

    result = install_from_url(
        "https://github.com/apple/swift-protobuf/releases/tag/v1.2.0", filters=["musl"], no_links=True
    )

    assert result.download.filename == "tool-x86_64-unknown-linux-musl.tar.gz"
    assert (app_dir / "github" / "apple" / "swift-protobuf" / "v1.2.0" / "bin" / "musl").exists()
    assert _records(app_dir)[0]["selection"]["filters"] == ["musl"]


@responses.activate
def test_install_from_url_pipx_wheel(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release(
        "releases/latest",
        "v1.0.0",
        {"tool-1.0-py3-none-any.whl": b"wheel", "tool-x86_64-unknown-linux-gnu.tar.gz": b"tar"},
    )
    commands: list[list[str]] = []

    def fake_run(command: list[str]) -> tuple[int, int, str]:
        commands.append(command)
        return 10, 0, "installed package tool 1.0"

    monkeypatch.setattr(utils, "_run_process_output", fake_run)

    result = install_from_url("https://github.com/apple/swift-protobuf", ext=".whl", pipx=True)

    assert result.install is not None
    assert result.install.pipx_name == "tool"
    assert commands[0][-1].endswith("tool-1.0-py3-none-any.whl")


@responses.activate
def test_install_from_url_update_rejects_installed_tag_without_download(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0")
    _serve_release("releases/latest", "v1.0.0", _platform_assets(tmp_path))

    with pytest.raises(ValueError, match="Target tag is already installed: v1.0.0"):
        install_from_url("https://github.com/apple/swift-protobuf", update=True, no_links=True)

    assert _download_calls() == []
    assert not (app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "tool-x86_64-unknown-linux-gnu.tar.gz").exists()


def _set_record_selection(app_dir: Path, selection: dict | None) -> None:
    metadata_path = app_dir / "installs.yaml"
    metadata = yaml.safe_load(metadata_path.read_text())
    metadata["repos"]["github/apple/swift-protobuf"]["installs"][0]["selection"] = selection
    metadata_path.write_text(yaml.safe_dump(metadata, sort_keys=False))


@responses.activate
def test_install_from_url_update_reuses_recorded_selection(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0", source_name=TARBALL)
    _set_record_selection(
        app_dir,
        {"os": "linux", "arch": "x86_64", "libc": "gnu", "ext": None, "filters": ["musl"], "source_url": "u"},
    )
    _serve_release("releases/latest", "v1.1.0", _platform_assets(tmp_path))

    result = install_from_url("https://github.com/apple/swift-protobuf", update=True, no_links=True)

    assert result.update is not None
    assert result.update.new_tag == "v1.1.0"
    assert result.download.filename == "tool-x86_64-unknown-linux-musl.tar.gz"
    record = _records(app_dir)[-1]
    assert record["tag"] == "v1.1.0"
    assert record["selection"]["filters"] == ["musl"]
    assert record["origin"] == "https://example.test/v1.1.0/tool-x86_64-unknown-linux-musl.tar.gz"
    assert (app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0").exists()


@responses.activate
def test_install_from_target_records_pattern(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release("releases/latest", "v1.0.0", _platform_assets(tmp_path))

    result = install_from_url("github/apple/swift-protobuf/*MUSL*", no_links=True)

    assert result.download.filename == "tool-x86_64-unknown-linux-musl.tar.gz"
    assert result.download.path.parent == app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0"
    [record] = _records(app_dir)
    assert record["selection"]["pattern"] == "*MUSL*"
    assert record["selection"]["source_url"] == "github/apple/swift-protobuf/*MUSL*"


@responses.activate
def test_install_from_url_update_reuses_recorded_pattern(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0", source_name=TARBALL)
    _set_record_selection(
        app_dir,
        {"os": "linux", "arch": "x86_64", "libc": "gnu", "ext": None, "filters": [], "pattern": "*musl*.tar.gz"},
    )
    _serve_release("releases/latest", "v1.1.0", _platform_assets(tmp_path))

    result = install_from_url("github/apple/swift-protobuf", update=True, no_links=True)

    assert result.download.filename == "tool-x86_64-unknown-linux-musl.tar.gz"
    assert _records(app_dir)[-1]["selection"]["pattern"] == "*musl*.tar.gz"


@responses.activate
def test_install_from_url_update_selects_old_record_by_tag(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v0.9.0", install_id="old-1", source_name=TARBALL)
    _write_install_record(app_dir, tag="v1.0.0", install_id="old-2", source_name=TARBALL)
    _set_record_selection(app_dir, {"os": "linux", "arch": "x86_64", "libc": "gnu", "filters": ["musl"]})
    _serve_release("releases/latest", "v1.1.0", _platform_assets(tmp_path))

    # Without --tag the newest version (v1.0.0, no recorded selection) carries over.
    report = resolve_install_url("github/apple/swift-protobuf", update=True).report()
    assert report["selected"] == "tool-x86_64-unknown-linux-gnu.tar.gz"
    result = install_from_url("github/apple/swift-protobuf", update=True, tag="v0.9.0", no_links=True)

    assert result.update is not None
    assert result.download.filename == "tool-x86_64-unknown-linux-musl.tar.gz"


@pytest.mark.parametrize(
    ("target", "kwargs", "message"),
    [
        ("github/apple/swift-protobuf/.zip", {"ext": ".tar.gz"}, "selector already sets the asset kind"),
        ("github/apple/swift-protobuf/*musl*", {"ext": ".tar.gz"}, "selector already sets the asset kind"),
        ("github/apple/swift-protobuf", {"tag": "v1"}, "only be used with update=True"),
        ("gitea/apple/swift-protobuf", {}, "not implemented for provider: gitea"),
    ],
)
def test_install_from_target_rejects_invalid_requests(monkeypatch, tmp_path, target, kwargs, message) -> None:
    _url_env(monkeypatch, tmp_path / "apps")

    with pytest.raises((ValueError, NotImplementedError), match=message):
        install_from_url(target, **kwargs)


@responses.activate
def test_install_from_url_update_options_replace_recorded_selection(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0", source_name=TARBALL)
    _set_record_selection(
        app_dir,
        {"os": "linux", "arch": "x86_64", "libc": "gnu", "ext": None, "filters": ["musl"], "source_url": "u"},
    )
    _serve_release("releases/latest", "v1.1.0", _platform_assets(tmp_path))

    result = install_from_url(
        "https://github.com/apple/swift-protobuf", update=True, filters=["gnu"], no_links=True
    )

    assert result.download.filename == "tool-x86_64-unknown-linux-gnu.tar.gz"


@responses.activate
def test_install_from_url_update_without_recorded_selection_detects_platform(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0", source_name=TARBALL)
    _serve_release("releases/latest", "v1.1.0", _platform_assets(tmp_path))

    result = install_from_url("https://github.com/apple/swift-protobuf", update=True, no_links=True)

    assert result.download.filename == "tool-x86_64-unknown-linux-gnu.tar.gz"


@responses.activate
def test_install_from_url_failure_keeps_download_and_retry_reuses_it(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release("releases/latest", "v1.0.0", _platform_assets(tmp_path))
    destination = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0"
    conflict = destination / "bin" / "gnu"
    conflict.parent.mkdir(parents=True)
    conflict.write_bytes(b"existing")
    downloaded = destination / "tool-x86_64-unknown-linux-gnu.tar.gz"

    with pytest.raises(FileExistsError) as exc:
        install_from_url("https://github.com/apple/swift-protobuf", no_links=True)

    notes = "\n".join(getattr(exc.value, "__notes__", ()))
    assert f"Downloaded file kept at {downloaded}" in notes
    assert "Retry with: gitnest install" in notes
    assert downloaded.exists()
    assert not (app_dir / "installs.yaml").exists()

    rmtree(conflict.parent)
    result = install_from_url("https://github.com/apple/swift-protobuf", no_links=True)

    assert result.download.reused is True
    assert len(_download_calls()) == 1
    [record] = _records(app_dir)
    assert record["origin"] == "https://example.test/v1.0.0/tool-x86_64-unknown-linux-gnu.tar.gz"


def test_install_from_url_rejects_commit_urls() -> None:
    with pytest.raises(ValueError, match="Commit URLs cannot be installed"):
        install_from_url("https://github.com/apple/swift-protobuf/commit/abc123")


def test_install_from_url_rejects_selection_options_for_file_urls() -> None:
    with pytest.raises(ValueError, match="cannot be used with a URL that names a file"):
        install_from_url(
            "https://github.com/apple/swift-protobuf/releases/download/v1.0.0/tool.zip", filters=["musl"]
        )


@responses.activate
def test_install_from_url_exact_asset_skips_detection(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release("releases/tags/v1.0.0", "v1.0.0", _platform_assets(tmp_path))

    result = install_from_url(
        "https://github.com/apple/swift-protobuf/releases/download/v1.0.0/tool-x86_64-unknown-linux-musl.tar.gz",
        no_links=True,
    )

    assert result.download.filename == "tool-x86_64-unknown-linux-musl.tar.gz"
    assert _records(app_dir)[0]["selection"]["os"] is None


@responses.activate
def test_install_from_url_rejects_venv_wheel_updates_before_any_request(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, kind="python_wheel", source_name="tool-1.0-py3-none-any.whl")

    with pytest.raises(ValueError, match="Wheels installed with --venv cannot be updated"):
        install_from_url("https://github.com/apple/swift-protobuf", update=True)

    assert len(responses.calls) == 0


@responses.activate
def test_install_from_url_refuses_a_foreign_asset_before_downloading(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release("releases/tags/v1.0.0", "v1.0.0", _platform_assets(tmp_path))

    with pytest.raises(ValueError, match=r"tool-aarch64-apple-darwin.tar.gz is built for macos, not for this machine"):
        install_from_url("https://github.com/apple/swift-protobuf/tree/v1.0.0", target_os="macos", arch="arm64")

    assert _download_calls() == []
    assert not (app_dir / "installs.yaml").exists()

    result = install_from_url(
        "https://github.com/apple/swift-protobuf/tree/v1.0.0",
        target_os="macos",
        arch="arm64",
        no_links=True,
        ignore_platform=True,
    )
    assert result.install is not None
    assert result.install.kind == "archive"


@responses.activate
def test_resolve_install_url_reports_without_side_effects(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release("releases/latest", "v1.0.0", _platform_assets(tmp_path))

    resolution = resolve_install_url("https://github.com/apple/swift-protobuf")

    assert resolution.outcome == "selected"
    assert resolution.report()["selected"] == "tool-x86_64-unknown-linux-gnu.tar.gz"
    assert _download_calls() == []
    assert not app_dir.exists()


def _appimage_assets(tmp_path: Path) -> dict[str, bytes]:
    return {
        "tool-x86_64.AppImage": b"appimage",
        "tool-x86_64-unknown-linux-gnu.tar.gz": _tar_bytes(tmp_path, {"tool/bin/gnu": b"gnu"}),
    }


class _PrefConf(_Conf):
    def __init__(self, app_dir: Path, assets: dict) -> None:
        super().__init__(app_dir)
        self.assets = assets

    def get(self, key: str) -> object:
        if key == "assets":
            return self.assets
        return super().get(key)


@responses.activate
def test_install_from_url_applies_configured_preferences(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    monkeypatch.setattr(remotes, "CONF", _PrefConf(app_dir, {"linux": {"preferred_extensions": [".AppImage"]}}))
    _serve_release("releases/latest", "v1.0.0", _appimage_assets(tmp_path))

    result = install_from_url("https://github.com/apple/swift-protobuf", no_links=True)

    assert result.download.filename == "tool-x86_64.AppImage"


@responses.activate
def test_update_keeps_installed_kind_despite_preferences(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    monkeypatch.setattr(remotes, "CONF", _PrefConf(app_dir, {"linux": {"preferred_extensions": [".tar.gz"]}}))
    _write_install_record(app_dir, tag="v1.0.0", kind="appimage", source_name="tool-x86_64.AppImage")
    _serve_release("releases/latest", "v1.1.0", _appimage_assets(tmp_path))

    resolution = resolve_install_url("https://github.com/apple/swift-protobuf", update=True)

    assert resolution.report()["selected"] == "tool-x86_64.AppImage"
    assert resolution.inputs.ext == ".appimage"


@responses.activate
def test_update_kind_lock_applies_to_records_without_selection(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0", kind="appimage", source_name="tool-x86_64.AppImage")
    _serve_release("releases/latest", "v1.1.0", _appimage_assets(tmp_path))

    resolution = resolve_install_url("https://github.com/apple/swift-protobuf", update=True)

    assert resolution.report()["selected"] == "tool-x86_64.AppImage"


@responses.activate
def test_update_fails_before_download_when_installed_kind_is_gone(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0", kind="appimage", source_name="tool-x86_64.AppImage")
    _serve_release("releases/latest", "v1.1.0", _platform_assets(tmp_path))

    with pytest.raises(platforms.AssetSelectionError) as exc:
        install_from_url("https://github.com/apple/swift-protobuf", update=True, no_links=True)

    assert "No release asset matches extension: .appimage" in str(exc.value)
    assert "pass --ext to choose another kind" in "\n".join(exc.value.__notes__)
    assert _download_calls() == []


@responses.activate
def test_update_explicit_ext_changes_kind(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0", kind="appimage", source_name="tool-x86_64.AppImage")
    _serve_release("releases/latest", "v1.1.0", _appimage_assets(tmp_path))

    resolution = resolve_install_url("https://github.com/apple/swift-protobuf", update=True, ext=".tar.gz")

    assert resolution.report()["selected"] == "tool-x86_64-unknown-linux-gnu.tar.gz"


@pytest.mark.parametrize(
    ("target", "selected"),
    [
        ("github/apple/swift-protobuf/.tar.gz", "tool-x86_64-unknown-linux-gnu.tar.gz"),
        ("github/apple/swift-protobuf/*.tar.gz", "tool-x86_64-unknown-linux-gnu.tar.gz"),
        ("github/apple/swift-protobuf/*x86_64*", "tool-x86_64.AppImage"),
    ],
)
@responses.activate
def test_update_target_selector_sets_or_keeps_kind(monkeypatch, tmp_path, target, selected) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0", kind="appimage", source_name="tool-x86_64.AppImage")
    _serve_release("releases/latest", "v1.1.0", _appimage_assets(tmp_path))

    resolution = resolve_install_url(target, update=True)

    assert resolution.report()["selected"] == selected


@responses.activate
def test_download_for_windows_uses_windows_preferences(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    monkeypatch.setattr(remotes, "CONF", _PrefConf(app_dir, {"windows": {"preferred_extensions": [".msi"]}}))
    _serve_release("releases/latest", "v1.0.0", {"tool-x64.msi": b"msi", "tool-windows-x64.zip": b"zip"})

    resolution = remotes.Github(owner="apple", repo="swift-protobuf").resolve_asset(
        platform=Platform("windows", "x86_64")
    )
    report = resolution.report()

    assert report["selected"] == "tool-x64.msi"
    assert report["preference"] == ".msi"


@responses.activate
def test_dry_run_report_lists_ignored_preferences(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    monkeypatch.setattr(
        remotes, "CONF", _PrefConf(app_dir, {"linux": {"preferred_extensions": [".exe", ".AppImage"]}})
    )
    _serve_release("releases/latest", "v1.0.0", _appimage_assets(tmp_path))

    report = resolve_install_url("https://github.com/apple/swift-protobuf").report()

    assert report["preference"] == ".appimage"
    assert report["ignored_preferences"] == [".exe"]


def test_invalid_preferences_fail_platform_selection(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    monkeypatch.setattr(remotes, "CONF", _PrefConf(app_dir, {"debian": {"preferred_extensions": [".deb"]}}))
    release = ReleaseInfo(
        id=1, tag_name="v1.0.0", name=None, url="u", created_at=None, published_at=None,
        classification="stable", assets=(), raw={},
    )

    with pytest.raises(ValueError, match="assets.debian"):
        remotes.Github(owner="apple", repo="swift-protobuf").resolve_asset(release=release)


# --- system package handoff ---------------------------------------------------

PKG_ASSETS = {"app_1.2.0_amd64.deb": b"deb-bytes", "app-1.2.0-x86_64.AppImage": b"appimage"}


def _debian_host(monkeypatch, installed: dict[str, tuple[str, ...]] | None = None) -> dict[str, tuple[str, ...]]:
    state = installed if installed is not None else {}
    monkeypatch.setattr(remotes, "host_package_kinds", lambda: frozenset({".deb"}))
    monkeypatch.setattr(syspkg, "detect_linux_family", lambda: "debian")

    def read_package(path):
        version = Path(path).name.split("_")[1]
        return PackageInfo(name="app", version=version, arch="amd64", kind=".deb")

    monkeypatch.setattr(syspkg, "read_package", read_package)
    monkeypatch.setattr(syspkg, "installed_versions", lambda name, kind: state.get(name, ()))
    return state


def _deb_prefs(app_dir: Path) -> _PrefConf:
    return _PrefConf(app_dir, {"linux": {"preferred_extensions": [".deb", ".AppImage"]}})


def _package_file(app_dir: Path, tag: str, version: str) -> Path:
    path = app_dir / "github" / "apple" / "swift-protobuf" / tag / f"app_{version}_amd64.deb"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"deb")
    return path


@responses.activate
def test_install_from_url_hands_off_preferred_deb(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _debian_host(monkeypatch)
    monkeypatch.setattr(remotes, "CONF", _deb_prefs(app_dir))
    _serve_release("releases/latest", "v1.2.0", PKG_ASSETS)

    result = install_from_url("https://github.com/apple/swift-protobuf")

    path = app_dir / "github" / "apple" / "swift-protobuf" / "v1.2.0" / "app_1.2.0_amd64.deb"
    assert result.install is None and result.update is None
    assert result.handoff is not None
    assert result.handoff.kind == "system_package"
    assert result.handoff.installer_command is None
    assert result.handoff.package_manager == "apt"
    origin = "https://example.test/v1.2.0/app_1.2.0_amd64.deb"
    assert result.handoff.command == f"sudo apt install {path} && gitnest install --confirm --origin {origin} {path}"
    assert result.handoff.confirm_command == f"gitnest install --confirm --origin {origin} {path}"
    assert path.read_bytes() == b"deb-bytes"
    assert not (app_dir / "installs.yaml").exists()


@responses.activate
def test_preferred_deb_on_arch_installs_appimage(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    monkeypatch.setattr(remotes, "CONF", _deb_prefs(app_dir))
    _serve_release("releases/latest", "v1.2.0", PKG_ASSETS)

    report = resolve_install_url("https://github.com/apple/swift-protobuf").report()

    assert report["selected"] == "app-1.2.0-x86_64.AppImage"
    assert report["preference_notes"] == [".deb skipped: .deb packages need a Debian-family system (apt)"]


@responses.activate
def test_explicit_deb_install_on_arch_fails_before_download(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release("releases/latest", "v1.2.0", PKG_ASSETS)

    with pytest.raises(platforms.AssetSelectionError, match="Debian-family"):
        install_from_url("https://github.com/apple/swift-protobuf", ext=".deb")
    assert _download_calls() == []


@responses.activate
def test_exact_deb_url_on_arch_fails_before_download(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    monkeypatch.setattr(syspkg, "detect_linux_family", lambda: None)
    _serve_release("releases/tags/v1.2.0", "v1.2.0", PKG_ASSETS)

    with pytest.raises(ValueError, match="Debian-family"):
        install_from_url("https://github.com/apple/swift-protobuf/releases/download/v1.2.0/app_1.2.0_amd64.deb")
    assert _download_calls() == []


def test_local_package_install_prints_handoff(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    _debian_host(monkeypatch)
    path = _package_file(app_dir, "v1.2.0", "1.2.0")

    with pytest.raises(ValueError) as exc:
        install(path)

    assert str(exc.value) == (
        f"gitnest does not install system packages. Run:\n  sudo apt install {path} && gitnest install --confirm {path}"
    )


def test_local_package_outside_layout_uses_placeholders(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(utils, "CONF", _Conf(tmp_path / "apps"))
    _debian_host(monkeypatch)
    path = tmp_path / "app_1.2.0_amd64.deb"
    path.write_bytes(b"deb")

    with pytest.raises(ValueError, match="--untrusted --from PROVIDER/OWNER/REPO/TAG"):
        install(path)


def test_confirm_records_system_package(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    _debian_host(monkeypatch, {"app": ("1.2.0",)})
    path = _package_file(app_dir, "v1.2.0", "1.2.0")

    info = confirm_system_package(path)

    assert info.kind == "system_package"
    assert info.source_removed and not path.exists()
    [record] = _records(app_dir)
    assert record["tag"] == "v1.2.0"
    assert (record["package_name"], record["package_version"], record["package_manager"]) == ("app", "1.2.0", "apt")
    assert record["selection"]["ext"] == ".deb"
    assert record["origin"] is None
    [item] = list_apps(installed=True).providers[0].owners[0].repos[0].tags[0].items
    assert (item.kind, item.package_name, item.package_version, item.package_manager) == (
        "system_package", "app", "1.2.0", "apt",
    )


def test_confirm_records_origin(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    _debian_host(monkeypatch, {"app": ("1.2.0",)})
    path = _package_file(app_dir, "v1.2.0", "1.2.0")

    confirm_system_package(path, origin="vendor portal")

    assert _records(app_dir)[0]["origin"] == "vendor portal"


@pytest.mark.parametrize(
    ("installed", "message"),
    [((("1.0.0",)), r"app 1\.2\.0 is not installed \(installed: 1\.0\.0\)"), ((), "not installed")],
)
def test_confirm_rejects_missing_or_other_version(monkeypatch, tmp_path, installed, message) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    _debian_host(monkeypatch, {"app": installed})
    path = _package_file(app_dir, "v1.2.0", "1.2.0")

    with pytest.raises(ValueError, match=message):
        confirm_system_package(path)
    assert path.exists()
    assert not (app_dir / "installs.yaml").exists()


def test_confirm_replaces_previous_version_record(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    state = _debian_host(monkeypatch, {"app": ("1.1.0",)})
    confirm_system_package(_package_file(app_dir, "v1.1.0", "1.1.0"))
    state["app"] = ("1.2.0",)

    confirm_system_package(_package_file(app_dir, "v1.2.0", "1.2.0"))

    assert [record["tag"] for record in _records(app_dir)] == ["v1.2.0"]
    assert not (app_dir / "github" / "apple" / "swift-protobuf" / "v1.1.0").exists()


def test_uninstall_system_package_hands_off_then_confirms(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    state = _debian_host(monkeypatch, {"app": ("1.2.0",)})
    confirm_system_package(_package_file(app_dir, "v1.2.0", "1.2.0"))
    record_id = _records(app_dir)[0]["id"]

    [handoff] = uninstall("apple/swift-protobuf").removed

    assert handoff.metadata_removed is False
    confirm = f"gitnest uninstall --confirm github/apple/swift-protobuf --id {shlex.quote(record_id)}"
    assert handoff.handoff == HandoffInfo(
        package_manager="apt",
        command=f"sudo apt remove app && {confirm}",
        confirm_command=confirm,
        package_name="app",
    )
    assert len(_records(app_dir)) == 1

    with pytest.raises(ValueError, match="still installed"):
        uninstall("apple/swift-protobuf", confirm=True)
    assert len(_records(app_dir)) == 1

    state["app"] = ()
    [removed] = uninstall("apple/swift-protobuf", install_id=record_id, confirm=True).removed

    assert removed.metadata_removed is True
    assert "github/apple/swift-protobuf" not in yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"]
    assert not (app_dir / "github" / "apple" / "swift-protobuf" / "v1.2.0").exists()


def test_uninstall_confirm_rejects_non_package_records(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    _write_install_record(app_dir)

    with pytest.raises(ValueError, match="only applies to system package records"):
        uninstall("apple/swift-protobuf", confirm=True)


@responses.activate
def test_update_system_package_hands_off_and_keeps_old_record(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _debian_host(monkeypatch, {"app": ("1.1.0",)})
    confirm_system_package(_package_file(app_dir, "v1.1.0", "1.1.0"))
    _serve_release("releases/latest", "v1.2.0", PKG_ASSETS)

    result = install_from_url("https://github.com/apple/swift-protobuf", update=True)

    assert result.handoff is not None
    assert result.download.filename == "app_1.2.0_amd64.deb"
    assert [record["tag"] for record in _records(app_dir)] == ["v1.1.0"]


def test_local_update_rejects_system_package_records(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    _debian_host(monkeypatch, {"app": ("1.1.0",)})
    confirm_system_package(_package_file(app_dir, "v1.1.0", "1.1.0"))
    new_source = _downloaded_tag_path(app_dir, "v1.2.0", "tool.zip")
    _zip_archive(new_source, {"tool/bin/run": b"run"})

    with pytest.raises(ValueError, match="install --update -D"):
        update(new_source)


def _linux_launcher_env(monkeypatch, app_dir: Path) -> None:
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    monkeypatch.setattr(utils.sys, "platform", "linux")


def _desktop_path(tmp_path: Path, name: str) -> Path:
    return tmp_path / "home" / ".local" / "share" / "applications" / f"gitnest-{name}.desktop"


def test_launcher_directory_follows_configured_bin_dir(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/run": b"#!/bin/sh\nexit 0\n"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir, BIN_DIR=tmp_path / "custom-bin"))
    monkeypatch.setattr(utils.sys, "platform", "linux")

    result = install(archive_path, links=(("tool", "bin/run"),))

    assert result.link_paths == (tmp_path / "custom-bin" / "tool",)
    assert not (tmp_path / "bin").exists()


def test_launcher_conflict_fails_before_creating_anything(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/a": b"#!/bin/sh\n", "tool/bin/b": b"#!/bin/sh\n"})
    _linux_launcher_env(monkeypatch, app_dir)
    taken = tmp_path / "bin" / "b"
    taken.parent.mkdir(parents=True)
    taken.write_text("other tool")

    with pytest.raises(FileExistsError, match=r"--link NAME:PATH") as excinfo:
        install(archive_path, links=(("a", "bin/a"), ("b", "bin/b")))

    assert str(taken) in str(excinfo.value)
    assert taken.read_text() == "other tool"
    assert not (tmp_path / "bin" / "a").exists()
    assert not _desktop_path(tmp_path, "a").exists()
    assert archive_path.exists()
    assert sorted(path.name for path in archive_path.parent.iterdir()) == ["tool.zip"]
    assert not (app_dir / "installs.yaml").exists()


def test_launcher_conflict_with_broken_symlink(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.tar.gz")
    _tar_archive(archive_path, {"tool/bin/run": b"#!/bin/sh\n"})
    _linux_launcher_env(monkeypatch, app_dir)
    broken = tmp_path / "bin" / "tool"
    broken.parent.mkdir(parents=True)
    broken.symlink_to(tmp_path / "gone")

    with pytest.raises(FileExistsError, match="Launcher path already exists"):
        install(archive_path, links=(("tool", "bin/run"),))

    assert broken.is_symlink()
    assert archive_path.exists()
    assert not (archive_path.parent / "bin").exists()


def test_untrusted_archive_conflict_removes_new_destination_and_retry_succeeds(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = tmp_path / "tool.zip"
    _zip_archive(archive_path, {"tool/bin/run": b"#!/bin/sh\n"})
    _linux_launcher_env(monkeypatch, app_dir)
    taken = tmp_path / "bin" / "tool"
    taken.parent.mkdir(parents=True)
    taken.write_text("other tool")
    context = {"untrusted": True, "provider": "github", "owner": "apple", "repo": "swift-protobuf", "tag": "v1.0.0"}

    with pytest.raises(FileExistsError):
        install(archive_path, links=(("tool", "bin/run"),), **context)

    destination = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0"
    assert not destination.exists()
    assert archive_path.exists()

    result = install(archive_path, links=(("other", "bin/run"),), **context)

    assert result.link_paths == (tmp_path / "bin" / "other",)
    assert not archive_path.exists()


def test_repeated_launcher_name_is_a_conflict(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/run": b"#!/bin/sh\n"})
    _linux_launcher_env(monkeypatch, app_dir)

    with pytest.raises(FileExistsError):
        install(archive_path, links=(("tool", "bin/run"), ("tool", "bin/run")))

    assert not (tmp_path / "bin" / "tool").exists()


def test_desktop_shortcut_quotes_paths_with_spaces(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "My Apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/run": b"#!/bin/sh\n"})
    _linux_launcher_env(monkeypatch, app_dir)

    install(archive_path, links=(("tool", "bin/run"),))

    executable = archive_path.parent / "bin" / "run"
    assert f'Exec="{executable}"\n' in _desktop_path(tmp_path, "tool").read_text()


def test_desktop_exec_value_escapes_special_characters() -> None:
    assert utils._desktop_exec_value('/a b/"q"/$x/`c`/100%/back\\slash') == (
        '"/a b/\\\\"q\\\\"/\\\\$x/\\\\`c\\\\`/100%%/back\\\\\\\\slash"'
    )


def test_desktop_entry_with_icon_and_window_metadata(monkeypatch) -> None:
    monkeypatch.setattr(utils.sys, "platform", "linux")
    metadata = utils.ShortcutMetadata(
        icon_path=Path("/apps/100% tool/v1/.gitnest-icon.png"),
        icon_source="appimage",
        startup_wm_class="Tool Win",
        categories="Office;Graphics",
    )

    text, executable = utils._shortcut_text("tool", Path("/apps/100% tool/v1/Tool.AppImage"), metadata)

    assert not executable
    assert text == (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=tool\n"
        'Exec="/apps/100%% tool/v1/Tool.AppImage"\n'
        "Icon=/apps/100% tool/v1/.gitnest-icon.png\n"
        "Terminal=false\n"
        "StartupWMClass=Tool Win\n"
        "Categories=Office;Graphics;\n"
    )


def test_desktop_entry_without_metadata_keeps_the_default_category(monkeypatch) -> None:
    monkeypatch.setattr(utils.sys, "platform", "linux")

    text, _executable = utils._shortcut_text("tool", Path("/apps/tool/bin/tool"))

    assert text == (
        "[Desktop Entry]\nType=Application\nName=tool\nExec=\"/apps/tool/bin/tool\"\nTerminal=false\nCategories=Utility;\n"
    )


def test_desktop_entry_icon_escapes_backslashes_only(monkeypatch) -> None:
    monkeypatch.setattr(utils.sys, "platform", "linux")
    metadata = utils.ShortcutMetadata(icon_path=Path("/a b/back\\slash/50%.svg"), icon_source="option")

    text, _executable = utils._shortcut_text("tool", Path("/a b/tool"), metadata)

    assert "Icon=/a b/back\\\\slash/50%.svg\n" in text


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_command_shortcuts_ignore_icon_metadata(monkeypatch, platform) -> None:
    monkeypatch.setattr(utils.sys, "platform", platform)
    metadata = utils.ShortcutMetadata(icon_path=Path("/x/icon.png"), icon_source="option", startup_wm_class="X")

    assert utils._shortcut_text("tool", Path("/x/tool"), metadata) == utils._shortcut_text("tool", Path("/x/tool"))


def test_uninstall_keeps_launchers_replaced_by_another_tool(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    link = tmp_path / "bin" / "tool"
    shortcut = _desktop_path(tmp_path, "tool")
    destination = _write_install_record(app_dir, link_paths=(link,), shortcut_paths=(shortcut,))
    link.unlink()
    link.write_text("#!/bin/sh\nexec /opt/other/tool\n")
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    [result] = uninstall("swift-protobuf").removed

    assert link.read_text() == "#!/bin/sh\nexec /opt/other/tool\n"
    assert not shortcut.exists()
    assert result.kept_paths == (link,)
    assert result.removed_paths == (shortcut, destination)
    assert any(str(link) in note and "no longer points" in note for note in result.notes)


def test_uninstall_keeps_symlink_retargeted_elsewhere(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    link = tmp_path / "bin" / "tool"
    _write_install_record(app_dir, link_paths=(link,))
    other = tmp_path / "other-tool"
    other.write_text("other")
    link.unlink()
    link.symlink_to(other)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    [result] = uninstall("swift-protobuf").removed

    assert link.is_symlink()
    assert result.kept_paths == (link,)


def test_uninstall_reports_missing_launchers(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    link = tmp_path / "bin" / "tool"
    _write_install_record(app_dir, link_paths=(link,))
    link.unlink()
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    [result] = uninstall("swift-protobuf").removed

    assert result.missing_paths == (link,)
    assert result.kept_paths == ()


def test_update_fails_before_uninstall_when_launcher_was_replaced(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    link = tmp_path / "bin" / "Toolbox"
    old_destination = _write_install_record(app_dir, link_paths=(link,))
    link.unlink()
    link.write_text("other tool")
    new_archive = _downloaded_tag_path(app_dir, "v2.0.0", "tool.zip")
    _zip_archive(new_archive, {"tool/bin/tool": b"#!/bin/sh\n"})
    _linux_launcher_env(monkeypatch, app_dir)

    with pytest.raises(FileExistsError, match="Toolbox"):
        update(new_archive)

    assert old_destination.exists()
    assert new_archive.exists()
    assert link.read_text() == "other tool"
    metadata = yaml.safe_load((app_dir / "installs.yaml").read_text())
    assert [item["tag"] for item in metadata["repos"]["github/apple/swift-protobuf"]["installs"]] == ["v1.0.0"]


def test_ensure_path_uses_configured_bin_dir(monkeypatch, tmp_path) -> None:
    target = tmp_path / "custom-bin"
    monkeypatch.setattr(utils, "CONF", _Conf(tmp_path / "apps", BIN_DIR=target))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setenv("PATH", f"/usr/bin:{target}")

    result = utils.ensure_path()

    assert result.target_path == target
    assert result.already_configured is True
    assert target.is_dir()
    assert result.notes == (f"Launcher directory {target} is already on PATH.",)


# --- nested owners --------------------------------------------------------------


def test_nested_direct_owner_install_list_update_and_uninstall(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    archive = tmp_path / "cli.zip"
    _zip_archive(archive, {"cli/bin/cli": b"run"})
    context = {"untrusted": True, "provider": "direct", "owner": "acme/tools", "repo": "cli"}

    installed = install(archive, tag="1.0", no_links=True, **context)

    destination = app_dir.joinpath("direct", "acme~tools", "cli", "1.0")
    assert installed.destination == destination
    assert destination.joinpath("bin", "cli").exists()
    repos = yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"]
    assert list(repos) == ["direct/acme/tools/cli"]
    assert (repos["direct/acme/tools/cli"]["owner"], repos["direct/acme/tools/cli"]["repo"]) == ("acme/tools", "cli")

    for installed_only in (False, True):
        [provider] = list_apps(installed=installed_only).providers
        [owner] = provider.owners
        assert (provider.name, owner.name, owner.repos[0].name) == ("direct", "acme/tools", "cli")
        assert len(owner.repos[0].tags) == 1

    second = tmp_path / "cli-2.zip"
    _zip_archive(second, {"cli/bin/cli": b"run-2"})
    updated = update(second, new_tag="2.0", no_links=True, **context)

    assert (updated.owner, updated.new_tag) == ("acme/tools", "2.0")
    assert app_dir.joinpath("direct", "acme~tools", "cli", "2.0", "bin", "cli").exists()
    assert [item.tag for item in uninstall("tools/cli", yes=True).removed] == ["1.0", "2.0"]
    assert yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"] == {}


@pytest.mark.parametrize("name", ["cli", "tools/cli", "acme/tools/cli", "direct/acme/tools/cli"])
def test_nested_apps_are_named_by_trailing_segments(monkeypatch, tmp_path, name: str) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    path = tmp_path / "cli.AppImage"
    path.write_bytes(b"app")
    install(path, untrusted=True, provider="direct", owner="acme/tools", repo="cli", tag="1.0", no_links=True)

    assert uninstall(name).removed[0].metadata_removed is True


@pytest.mark.parametrize("name", ["ols/cli", "acme/cli", "x/acme/tools/cli"])
def test_partial_segments_do_not_name_nested_apps(monkeypatch, tmp_path, name: str) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    path = tmp_path / "cli.AppImage"
    path.write_bytes(b"app")
    install(path, untrusted=True, provider="direct", owner="acme/tools", repo="cli", tag="1.0", no_links=True)

    with pytest.raises(ValueError, match="No installed repo matches"):
        uninstall(name)


def test_trusted_install_from_nested_owner_directory(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive = app_dir.joinpath("direct", "acme~tools", "cli", "1.0", "cli.zip")
    archive.parent.mkdir(parents=True)
    _zip_archive(archive, {"cli/bin/cli": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(archive, no_links=True)

    assert result.destination == archive.parent
    record = yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"]["direct/acme/tools/cli"]["installs"][0]
    assert (record["owner"], record["repo"], record["tag"]) == ("acme/tools", "cli", "1.0")


def test_untrusted_install_rejects_nested_owner_on_github(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(utils, "CONF", _Conf(tmp_path / "apps"))
    path = tmp_path / "tool.AppImage"
    path.write_bytes(b"app")

    with pytest.raises(ValueError, match="github does not support nested groups"):
        install(path, untrusted=True, provider="github", owner="a/b", repo="c", tag="v1", no_links=True)
    assert path.exists()


def test_nested_package_handoff_uses_the_nested_form(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(utils, "CONF", _Conf(tmp_path / "apps"))
    monkeypatch.setattr(syspkg, "detect_linux_family", lambda: "debian")
    package = tmp_path / "cli_1.0_amd64.deb"
    package.write_bytes(b"deb")

    with pytest.raises(ValueError) as excinfo:
        install(package, untrusted=True, provider="direct", owner="acme/tools", repo="cli", tag="1.0")

    assert "--untrusted --from direct/acme/tools/cli/-/1.0" in str(excinfo.value)


# --- release channels -----------------------------------------------------------


def _serve_prerelease_list(tmp_path: Path, tag: str) -> None:
    """Serve ``/releases`` with a draft and the pre-release ``tag`` (newest first)."""
    assets = _platform_assets(tmp_path)
    draft = _release_json("v9.9.9", {}) | {"draft": True}
    pre = _release_json(tag, assets) | {"prerelease": True}
    responses.get(f"{GITHUB_API}/releases", json=[draft, pre], status=200)
    for name, content in assets.items():
        responses.get(f"{GITHUB_API}/releases/assets/{tag}/{name}", body=content, status=200)


@responses.activate
def test_install_from_url_records_the_channel(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_prerelease_list(tmp_path, "v2.0.0-rc1")

    result = install_from_url("github/apple/swift-protobuf", prerelease=True, no_links=True)

    assert result.download.tag_name == "v2.0.0-rc1"
    [record] = _records(app_dir)
    assert record["selection"]["channel"] == "prerelease"


@pytest.mark.parametrize(("channel", "prerelease", "expected"), [
    ("prerelease", False, "v2.0.0-rc1"),
    ("stable", False, "v1.1.0"),
    (None, False, "v1.1.0"),
    ("stable", True, "v2.0.0-rc1"),
])
@responses.activate
def test_update_keeps_or_switches_the_channel(monkeypatch, tmp_path, channel, prerelease, expected) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0", source_name=TARBALL)
    selection = {"os": "linux", "arch": "x86_64", "libc": "gnu", "ext": None, "filters": [], "source_url": "u"}
    if channel is not None:
        selection["channel"] = channel
    _set_record_selection(app_dir, selection)
    _serve_release("releases/latest", "v1.1.0", _platform_assets(tmp_path))
    _serve_prerelease_list(tmp_path, "v2.0.0-rc1")

    result = install_from_url("github/apple/swift-protobuf", update=True, prerelease=prerelease, no_links=True)

    assert result.update is not None and result.update.new_tag == expected
    record = _records(app_dir)[-1]
    assert record["selection"]["channel"] == ("prerelease" if expected == "v2.0.0-rc1" else "stable")


@responses.activate
def test_dry_run_update_reports_the_recorded_channel(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _write_install_record(app_dir, tag="v1.0.0", source_name=TARBALL)
    _set_record_selection(app_dir, {"os": "linux", "arch": "x86_64", "libc": "gnu", "channel": "prerelease"})
    _serve_prerelease_list(tmp_path, "v2.0.0-rc1")

    report = resolve_install_url("github/apple/swift-protobuf", update=True).report()

    assert (report["release"], report["channel"]) == ("v2.0.0-rc1", "prerelease")


# --- name-only links ----------------------------------------------------------------

SCRIPT = b"#!/bin/sh\nexit 0\n"


def _launcher(tmp_path: Path, name: str) -> Path:
    return tmp_path.joinpath("bin", name)


def test_name_only_link_runs_a_versioned_appimage(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "Joplin-3.7.24.AppImage")
    path.write_bytes(b"appimage")
    _linux_launcher_env(monkeypatch, app_dir)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    result = install(path, links=(("joplin", None),))

    assert result.link_paths == (_launcher(tmp_path, "joplin"),)
    assert _launcher(tmp_path, "joplin").resolve() == path.resolve()
    assert result.shortcut_paths == (_desktop_path(tmp_path, "joplin"),)
    assert _desktop_path(tmp_path, "joplin").exists()
    [record] = _records(app_dir)
    assert record["executable_paths"] == [str(path.resolve())]


def test_name_only_link_prefers_the_executable_named_like_it(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "nvim.tar.gz")
    _tar_archive(
        archive_path,
        {
            "nvim/bin/nvim": b"\x7fELF",
            "nvim/lib/nvim/parser/c.so": b"\x7fELF",
            "nvim/lib/nvim/parser/lua.so": b"\x7fELF",
            "nvim/share/doc.txt": b"doc",
        },
        modes={"nvim/bin/nvim": 0o755, "nvim/lib/nvim/parser/c.so": 0o755, "nvim/lib/nvim/parser/lua.so": 0o755},
    )
    _linux_launcher_env(monkeypatch, app_dir)

    result = install(archive_path, links=(("nvim", None),))

    executable = archive_path.parent.joinpath("bin", "nvim").resolve()
    assert result.executable_paths == (executable,)
    assert _launcher(tmp_path, "nvim").resolve() == executable


def test_name_only_link_ignores_windows_executable_suffixes_and_case(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/RG.exe": b"MZ", "tool/helper.cmd": b"@echo off", "tool/doc.txt": b"doc"})
    _linux_launcher_env(monkeypatch, app_dir)

    result = install(archive_path, links=(("rg", None),))

    executable = archive_path.parent.joinpath("RG.exe").resolve()
    assert result.executable_paths == (executable,)
    assert _launcher(tmp_path, "rg").resolve() == executable


def test_name_only_links_resolve_each_on_its_own(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "uv.tar.gz")
    _tar_archive(archive_path, {"uv/uv": SCRIPT, "uv/uvx": SCRIPT})
    _linux_launcher_env(monkeypatch, app_dir)

    install(archive_path, links=(("uv", None), ("uvx", None)))

    destination = archive_path.parent
    assert _launcher(tmp_path, "uv").resolve() == destination.joinpath("uv").resolve()
    assert _launcher(tmp_path, "uvx").resolve() == destination.joinpath("uvx").resolve()


def test_name_only_and_name_path_links_combine(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/bin/tool": SCRIPT, "tool/libexec/helper": SCRIPT})
    _linux_launcher_env(monkeypatch, app_dir)

    result = install(archive_path, links=(("tool", None), ("helper", "libexec/helper")))

    destination = archive_path.parent
    assert result.link_paths == (_launcher(tmp_path, "tool"), _launcher(tmp_path, "helper"))
    assert _launcher(tmp_path, "tool").resolve() == destination.joinpath("bin", "tool").resolve()
    assert _launcher(tmp_path, "helper").resolve() == destination.joinpath("libexec", "helper").resolve()


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"tool/bin/a": SCRIPT, "tool/bin/b": SCRIPT}, r"no executable is named tool .*: bin/a, bin/b\."),
        ({"tool/README": b"text"}, r"no executable was detected"),
    ],
)
def test_unresolvable_name_only_link_changes_nothing(monkeypatch, tmp_path, files, message) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, files)
    _linux_launcher_env(monkeypatch, app_dir)

    with pytest.raises(ValueError, match=message) as excinfo:
        install(archive_path, links=(("tool", None),))

    assert "launcher 'tool'" in str(excinfo.value)
    assert "--link NAME:PATH" in str(excinfo.value)
    assert not _launcher(tmp_path, "tool").exists()
    assert not _desktop_path(tmp_path, "tool").exists()
    assert sorted(path.name for path in archive_path.parent.iterdir()) == ["tool.zip"]
    assert not (app_dir / "installs.yaml").exists()


def test_name_only_link_with_two_matching_executables_fails(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    archive_path = _downloaded_path(app_dir, "tool.zip")
    _zip_archive(archive_path, {"tool/rg": SCRIPT, "tool/rg.exe": b"MZ"})
    _linux_launcher_env(monkeypatch, app_dir)

    with pytest.raises(ValueError, match=r"several executables are named rg .*: rg, rg\.exe\."):
        install(archive_path, links=(("rg", None),))


def test_windows_installer_ignores_name_only_links(monkeypatch, tmp_path) -> None:
    _pin_host(monkeypatch, "windows")
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool-setup.exe")
    path.write_bytes(b"MZ")
    commands: list[list[str]] = []
    monkeypatch.setattr(utils.subprocess, "Popen", lambda command, **kwargs: commands.append(command))
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(ValueError, match="gitnest does not run installers"):
        install(path, links=(("app", None),))

    assert commands == []
    assert path.exists()
    assert not _launcher(tmp_path, "app").exists()


def test_pipx_install_ignores_name_only_links(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool-1.0-py3-none-any.whl")
    path.write_bytes(b"wheel")
    monkeypatch.setattr(utils, "_run_process_output", lambda command: (10, 0, "installed package tool 1.0"))
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    result = install(path, pipx=True, links=(("app", None),))

    assert result.kind == "pipx"
    assert result.link_paths == ()
    assert not _launcher(tmp_path, "app").exists()


@responses.activate
def test_install_from_url_resolves_name_only_links(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    monkeypatch.setattr(utils.sys, "platform", "linux")
    assets = {
        "ripgrep-x86_64-unknown-linux-musl.tar.gz": _tar_bytes(
            tmp_path, {"ripgrep/rg": SCRIPT, "ripgrep/complete/rg.bash": b"complete"}
        )
    }
    _serve_release("releases/latest", "v1.0.0", assets)

    result = install_from_url("github/apple/swift-protobuf", links=[("rg", None)])

    executable = app_dir.joinpath("github", "apple", "swift-protobuf", "v1.0.0", "rg").resolve()
    assert result.install is not None
    assert result.install.link_paths == (_launcher(tmp_path, "rg"),)
    assert _launcher(tmp_path, "rg").resolve() == executable
    assert _records(app_dir)[0]["executable_paths"] == [str(executable)]


# --- SHA-256 verification of installs ---------------------------------------------------


LINUX_TAR = "tool-x86_64-unknown-linux-gnu.tar.gz"
APPIMAGE = "tool-x86_64.AppImage"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _serve_digests(endpoint: str, tag: str, assets: dict[str, bytes], digests: dict[str, bytes]) -> None:
    """Serve a release whose assets in ``digests`` carry a forge digest of the given bytes."""
    payload = _release_json(tag, assets)
    for asset in payload["assets"]:  # type: ignore[union-attr]
        if asset["name"] in digests:
            asset["digest"] = f"sha256:{_sha(digests[asset['name']])}"
    responses.get(f"{GITHUB_API}/{endpoint}", json=payload, status=200)
    for name, content in assets.items():
        responses.get(f"{GITHUB_API}/releases/assets/{tag}/{name}", body=content, status=200)


@responses.activate
def test_one_step_install_records_the_forge_verification(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    assets = _platform_assets(tmp_path)
    _serve_digests("releases/latest", "v1.0.0", assets, {LINUX_TAR: assets[LINUX_TAR]})

    result = install_from_url("github/apple/swift-protobuf", no_links=True)

    expected = Verification("verified", "forge", None, _sha(assets[LINUX_TAR]))
    assert result.download.verification == expected
    assert result.install is not None and result.install.verification == expected
    [record] = _records(app_dir)
    assert (record["sha256"], record["digest_source"], record["checksum_file"]) == (expected.sha256, "forge", None)
    [item] = list_apps(installed=True).providers[0].owners[0].repos[0].tags[0].items
    assert item.verification == expected


@responses.activate
def test_one_step_install_without_a_digest_is_recorded_unverified(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    assets = _platform_assets(tmp_path)
    _serve_release("releases/latest", "v1.0.0", assets)

    install_from_url("github/apple/swift-protobuf", no_links=True)

    [record] = _records(app_dir)
    assert (record["sha256"], record["digest_source"]) == (_sha(assets[LINUX_TAR]), None)


@responses.activate
def test_remote_mismatch_installs_nothing_and_retries_from_the_target(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_digests("releases/latest", "v1.0.0", _platform_assets(tmp_path), {LINUX_TAR: b"other"})

    with pytest.raises(DigestMismatchError) as exc:
        install_from_url("github/apple/swift-protobuf/*gnu*", links=(("tool", None),), require_digest=True)

    destination = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0"
    assert list(destination.iterdir()) == []
    assert not (app_dir / "installs.yaml").exists()
    assert not (tmp_path / "bin").exists()
    notes = "\n".join(exc.value.__notes__)
    assert "Downloaded file kept" not in notes
    assert "Retry with: gitnest install -D --link tool --require-digest 'github/apple/swift-protobuf/*gnu*'" in notes


@responses.activate
def test_wheel_is_never_run_after_a_mismatch(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release("releases/latest", "v1.0.0", {"tool-1.0-py3-none-any.whl": b"wheel"})
    monkeypatch.setattr(utils, "_run_process_output", lambda command: pytest.fail("pipx ran"))

    with pytest.raises(DigestMismatchError):
        install_from_url("github/apple/swift-protobuf", ext=".whl", pipx=True, sha256=_sha(b"other"))
    assert not (app_dir / "installs.yaml").exists()


@responses.activate
def test_failed_pipx_after_a_verified_download_retries_with_the_digest(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    wheel = {"tool-1.0-py3-none-any.whl": b"wheel"}
    _serve_digests("releases/latest", "v1.0.0", wheel, wheel)
    monkeypatch.setattr(utils, "_run_process_output", lambda command: (1, 2, "boom"))

    with pytest.raises(utils.InstallFailedError) as exc:
        install_from_url("github/apple/swift-protobuf", ext=".whl", pipx=True)

    path = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0" / "tool-1.0-py3-none-any.whl"
    assert f"Retry with: gitnest install --pipx --sha256 {_sha(b'wheel')} {path}" in exc.value.__notes__


@pytest.mark.parametrize("no_links", [False, True])
@responses.activate
def test_installed_appimage_survives_a_wrong_pin(monkeypatch, tmp_path, no_links) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    monkeypatch.setattr(utils.sys, "platform", "linux")
    _serve_release("releases/latest", "v1.0.0", {APPIMAGE: b"appimage"})
    links = None if no_links else (("tool", None),)
    install_from_url("github/apple/swift-protobuf", links=links, no_links=no_links)
    records = _records(app_dir)
    installed = app_dir / "github" / "apple" / "swift-protobuf" / "v1.0.0" / APPIMAGE

    with pytest.raises(DigestMismatchError) as exc:
        install_from_url("github/apple/swift-protobuf", no_links=True, sha256=_sha(b"wrong"))

    assert installed.read_bytes() == b"appimage"
    assert _records(app_dir) == records
    assert no_links or (tmp_path / "bin" / "tool").resolve() == installed
    assert any(f"Kept {installed}" in note for note in exc.value.__notes__)


def test_local_mismatch_keeps_the_file_and_records_nothing(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool.tar.gz")
    _tar_archive(path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))

    with pytest.raises(DigestMismatchError, match=rf"expected {_sha(b'x')} \(user\), got {file_sha256(path)}"):
        install(path, sha256=_sha(b"x"))
    assert path.exists()
    assert sorted(item.name for item in path.parent.iterdir()) == ["tool.tar.gz"]
    assert not (app_dir / "installs.yaml").exists()


def test_direct_app_with_a_digest_is_recorded_verified_by_the_user(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    path = tmp_path / "downloads" / "tool.tar.gz"
    path.parent.mkdir()
    _tar_archive(path, {"tool/bin/run": b"run"})
    digest = file_sha256(path)

    info = install(
        path, untrusted=True, provider="direct", owner="acme", repo="tool", tag="1.0", sha256=f"sha256:{digest.upper()}"
    )

    assert info.verification == Verification("verified", "user", None, digest)
    record = yaml.safe_load((app_dir / "installs.yaml").read_text())["repos"]["direct/acme/tool"]["installs"][0]
    assert (record["sha256"], record["digest_source"]) == (digest, "user")


def test_required_verification_refuses_a_local_file_without_sha256(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    path = _downloaded_path(app_dir, "tool.tar.gz")
    _tar_archive(path, {"tool/bin/run": b"run"})
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir, REQUIRE_DIGEST=True))

    with pytest.raises(DigestRequiredError, match="--sha256"):
        install(path)
    assert path.exists() and not (app_dir / "installs.yaml").exists()

    assert install(path, sha256=file_sha256(path)).verification.verified  # type: ignore[union-attr]


@responses.activate
def test_required_verification_refuses_a_remote_file_before_downloading(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    _serve_release("releases/latest", "v1.0.0", _platform_assets(tmp_path))

    with pytest.raises(DigestRequiredError):
        install_from_url("github/apple/swift-protobuf", no_links=True, require_digest=True)
    assert _download_calls() == []


def test_update_records_the_new_files_own_verification(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    old = _downloaded_tag_path(app_dir, "v1.0.0", "tool.tar.gz")
    _tar_archive(old, {"tool/bin/run": b"v1"})
    install(old, no_links=True, sha256=file_sha256(old))
    new = _downloaded_tag_path(app_dir, "v2.0.0", "tool.tar.gz")
    _tar_archive(new, {"tool/bin/run": b"v2"})
    digest = file_sha256(new)

    result = update(new, no_links=True)

    assert result.install.verification == Verification("unverified", sha256=digest)
    by_tag = {record["tag"]: record for record in _records(app_dir)}
    assert by_tag["v1.0.0"]["digest_source"] == "user"
    assert (by_tag["v2.0.0"]["sha256"], by_tag["v2.0.0"]["digest_source"]) == (digest, None)


@responses.activate
def test_package_handoff_confirm_command_carries_the_verified_digest(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    _url_env(monkeypatch, app_dir)
    state = _debian_host(monkeypatch)
    _serve_digests("releases/latest", "v1.2.0", PKG_ASSETS, {"app_1.2.0_amd64.deb": b"deb-bytes"})

    result = install_from_url("github/apple/swift-protobuf", ext=".deb")

    assert result.handoff is not None
    assert f"--sha256 {_sha(b'deb-bytes')} " in result.handoff.confirm_command
    assert result.handoff.command.endswith(result.handoff.confirm_command)

    state["app"] = ("1.2.0",)
    info = confirm_system_package(result.download.path, keep_source=True, sha256=_sha(b"deb-bytes"))
    assert info.verification == Verification("verified", "user", None, _sha(b"deb-bytes"))
    assert _records(app_dir)[0]["digest_source"] == "user"


def test_confirm_without_sha256_records_unverified_and_checks_a_given_digest(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    _debian_host(monkeypatch, {"app": ("1.2.0",)})
    path = _package_file(app_dir, "v1.2.0", "1.2.0")

    with pytest.raises(DigestMismatchError):
        confirm_system_package(path, sha256=_sha(b"other"))
    assert path.exists() and not (app_dir / "installs.yaml").exists()

    info = confirm_system_package(path)
    assert info.verification == Verification("unverified", sha256=_sha(b"deb"))


def test_local_package_handoff_command_carries_a_matching_user_digest(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    _debian_host(monkeypatch)
    path = _package_file(app_dir, "v1.2.0", "1.2.0")

    with pytest.raises(ValueError, match=rf"--confirm --sha256 {_sha(b'deb')} "):
        install(path, sha256=_sha(b"deb"))


def test_records_of_earlier_versions_load_as_unknown(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    path = _downloaded_path(app_dir, "tool.tar.gz")
    _tar_archive(path, {"tool/bin/run": b"run"})
    install(path, no_links=True)
    data = yaml.safe_load((app_dir / "installs.yaml").read_text())
    for key in ("sha256", "digest_source", "checksum_file"):
        del data["repos"]["github/apple/swift-protobuf"]["installs"][0][key]
    (app_dir / "installs.yaml").write_text(yaml.safe_dump(data))

    [item] = list_apps(installed=True).providers[0].owners[0].repos[0].tags[0].items
    assert item.verification == Verification("unknown")


def test_app_bundles_are_unknown_and_refuse_verification(monkeypatch, tmp_path) -> None:
    app_dir = tmp_path / "apps"
    bundle = _downloaded_path(app_dir, "Tool.app")
    bundle.mkdir()
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir, REQUIRE_DIGEST=True))

    with pytest.raises(ValueError, match="Tool.app is a directory: SHA-256 verification needs a regular file"):
        install(bundle)
    with pytest.raises(ValueError, match="is a directory"):
        install(bundle, sha256=_sha(b"x"), require_digest=False)
    assert not (app_dir / "installs.yaml").exists()

    info = install(bundle, require_digest=False)
    assert info.verification == Verification("unknown")
    [record] = _records(app_dir)
    assert (record["kind"], record["sha256"], record["digest_source"]) == ("app_bundle", None, None)
