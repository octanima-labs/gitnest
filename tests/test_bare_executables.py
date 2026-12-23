"""Bare executables: native programs published as one file without an extension."""

from __future__ import annotations

import io
import os
import struct
from pathlib import Path

import pytest
import responses
from tui_support import archive, isolate, records, serve_release, tag_dir

from gitnest import (
    install,
    install_from_url,
    list_apps,
    platforms,
    switch,
    uninstall,
    update,
    utils,
)
from gitnest.platforms import Platform

REPO = "github/acme/tool"
ASCIINEMA = "github/asciinema/asciinema"
UNTRUSTED = {"untrusted": True, "provider": "github", "owner": "acme", "repo": "tool"}
EM_386, EM_ARM, EM_X86_64, EM_AARCH64 = 3, 40, 62, 183
CPU_X86_64, CPU_ARM64 = 0x01000007, 0x0100000C


def _elf(machine: int = EM_X86_64) -> bytes:
    ident = b"\x7fELF" + bytes([2, 1, 1]) + bytes(9)
    return ident + struct.pack("<HH", 2, machine) + bytes(44)


def _macho(cpu: int = CPU_ARM64) -> bytes:
    return b"\xcf\xfa\xed\xfe" + struct.pack("<I", cpu) + bytes(24)


def _universal(*cpus: int) -> bytes:
    entries = b"".join(struct.pack(">IIIII", cpu, 0, 4096, 0, 12) for cpu in cpus)
    return b"\xca\xfe\xba\xbe" + struct.pack(">I", len(cpus)) + entries


def _file(directory: Path, name: str, content: bytes) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(content)
    return path


def _link(tmp_path: Path, name: str = "tool") -> Path:
    return tmp_path / "bin" / name


def _desktop(tmp_path: Path, name: str = "tool") -> Path:
    return tmp_path / "home" / ".local" / "share" / "applications" / f"gitnest-{name}.desktop"


def _record(app_dir: Path, tag: str, repo_key: str = REPO) -> dict:
    return next(record for record in records(app_dir, repo_key) if record["tag"] == tag)


@pytest.fixture
def app_dir(monkeypatch, tmp_path) -> Path:
    return isolate(monkeypatch, tmp_path)


@pytest.fixture
def macos_arm64(monkeypatch) -> None:
    monkeypatch.setattr(platforms, "_system", lambda: "Darwin")
    monkeypatch.setattr(platforms, "detect_platform", lambda: Platform("macos", "arm64"))


# --- native program check -----------------------------------------------------


@pytest.mark.parametrize(
    ("content", "os_name", "arches"),
    [
        (_elf(EM_X86_64), "linux", ("x86_64",)),
        (_elf(EM_AARCH64), "linux", ("arm64",)),
        (_macho(CPU_ARM64), "macos", ("arm64",)),
        (_universal(CPU_X86_64, CPU_ARM64), "macos", ("x86_64", "arm64")),
        (b"\xca\xfe\xba\xbf" + struct.pack(">I", 1) + struct.pack(">IIQQII", CPU_ARM64, 0, 0, 0, 0, 0), "macos", ("arm64",)),
        (b"\xca\xfe\xba\xbe\x00\x00\x00\x41" + bytes(32), None, ()),  # a Java class file, major version 65
        (b"#!/bin/sh\necho hi\n", None, ()),
        (b"", None, ()),
    ],
)
def test_native_format(tmp_path, content, os_name, arches) -> None:
    found = utils._native_format(_file(tmp_path, "tool", content))
    assert (found.os, found.arches) == (os_name, arches)


def test_universal_binary_installs_on_macos(tmp_path, macos_arm64) -> None:
    utils._check_native_program(_file(tmp_path, "tool", _universal(CPU_X86_64, CPU_ARM64)), ignore_platform=False)


def test_rosetta_binary_installs_on_apple_silicon(tmp_path, macos_arm64) -> None:
    utils._check_native_program(_file(tmp_path, "tool", _macho(CPU_X86_64)), ignore_platform=False)


def test_elf_is_not_a_macos_program(tmp_path, macos_arm64) -> None:
    with pytest.raises(ValueError, match=r"tool is not a macOS program: it is an ELF \(Linux\) program for x86_64"):
        utils._check_native_program(_file(tmp_path, "tool", _elf()), ignore_platform=True)


# --- installing ---------------------------------------------------------------


def test_untrusted_local_binary_installs_with_a_launcher_and_no_shortcut(app_dir, tmp_path) -> None:
    source = _file(tmp_path / "src", "tool", _elf())

    info = install(source, tag="1.2", links=(("tool", None),), **UNTRUSTED)

    installed = tag_dir(app_dir, REPO, "1.2") / "tool"
    assert info.kind == "executable"
    assert installed.read_bytes() == _elf()
    assert os.access(installed, os.X_OK)
    assert _link(tmp_path).resolve() == installed
    assert info.shortcut_paths == ()
    assert not _desktop(tmp_path).exists()
    record = _record(app_dir, "1.2")
    assert (record["kind"], record["shortcut_paths"]) == ("executable", [])
    assert record["link_paths"] == [str(_link(tmp_path))]


def test_32_bit_x86_program_installs_on_x86_64(app_dir, tmp_path) -> None:
    info = install(_file(tmp_path / "src", "tool", _elf(EM_386)), tag="1.2", **UNTRUSTED)
    assert info.kind == "executable"


@pytest.mark.parametrize(
    ("content", "found"),
    [(b"just some notes\n", "a text file"), (b"#!/bin/sh\necho hi\n", r"a script \(#!/bin/sh\)")],
)
def test_file_that_is_not_a_program_changes_nothing(app_dir, tmp_path, content, found) -> None:
    source = _file(tmp_path / "src", "notes", content)

    with pytest.raises(ValueError, match=f"notes is not a Linux program: it is {found}"):
        install(source, tag="1.2", links=(("tool", None),), **UNTRUSTED)

    assert source.exists()
    assert records(app_dir, REPO) == []
    assert not _link(tmp_path).exists()


def test_wrong_architecture_fails_unless_ignored(app_dir, tmp_path) -> None:
    source = _file(tmp_path / "src", "tool", _elf(EM_AARCH64))

    with pytest.raises(ValueError, match=r"tool is an ELF \(Linux\) program for arm64, not for this machine"):
        install(source, tag="1.2", **UNTRUSTED)
    assert records(app_dir, REPO) == []

    info = install(source, tag="1.2", ignore_platform=True, **UNTRUSTED)
    assert info.kind == "executable"


def test_shared_library_is_not_a_bare_executable(app_dir, tmp_path) -> None:
    with pytest.raises(ValueError, match="Unsupported install archive: libtool.so"):
        install(_file(tmp_path / "src", "libtool.so", _elf()), tag="1.2", **UNTRUSTED)


def test_check_install_source_runs_the_native_check(app_dir, tmp_path) -> None:
    good = utils.check_install_source(_file(tmp_path / "src", "tool", _elf()), tag="1.2", **UNTRUSTED)
    assert good.kind == "executable"
    with pytest.raises(ValueError, match="not a Linux program"):
        utils.check_install_source(_file(tmp_path / "src", "notes", b"text\n"), tag="1.2", **UNTRUSTED)


def test_interactive_question_proposes_the_repository_name(app_dir, tmp_path, monkeypatch) -> None:
    class _TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sys.stdin", _TTY("1\n\n"))

    install(_file(tmp_path / "src", "tool-x86_64-unknown-linux-gnu", _elf()), tag="1.2", **UNTRUSTED)

    assert _link(tmp_path).resolve() == tag_dir(app_dir, REPO, "1.2") / "tool-x86_64-unknown-linux-gnu"


def test_no_links_installs_without_launchers(app_dir, tmp_path) -> None:
    info = install(_file(tmp_path / "src", "tool", _elf()), tag="1.2", no_links=True, **UNTRUSTED)
    assert (info.link_paths, info.shortcut_paths) == ((), ())


def test_foreign_desktop_entry_does_not_block_the_launcher(app_dir, tmp_path) -> None:
    foreign = _file(_desktop(tmp_path).parent, _desktop(tmp_path).name, b"[Desktop Entry]\nName=other\n")

    install(_file(tmp_path / "src", "tool", _elf()), tag="1.2", links=(("tool", None),), **UNTRUSTED)

    assert foreign.read_bytes() == b"[Desktop Entry]\nName=other\n"
    assert _link(tmp_path).is_symlink()


def test_icon_option_is_not_used(app_dir, tmp_path) -> None:
    icon = _file(tmp_path, "logo.png", b"\x89PNG\r\n\x1a\n")

    info = install(_file(tmp_path / "src", "tool", _elf()), tag="1.2", links=(("tool", None),), icon=icon, **UNTRUSTED)

    assert f"Bare executables get no user-menu shortcut, so --icon {icon} was not used." in info.notes
    assert info.icon_path is None
    assert not list(tag_dir(app_dir, REPO, "1.2").glob(".gitnest-icon.*"))


# --- versions -----------------------------------------------------------------


def test_update_switch_and_uninstall(app_dir, tmp_path) -> None:
    install(_file(tmp_path / "v1", "tool-v1-linux-amd64", _elf()), tag="v1", links=(("tool", None),), **UNTRUSTED)

    result = update(_file(tmp_path / "v2", "tool-v2-linux-amd64", _elf()), new_tag="v2", **UNTRUSTED)

    v1 = tag_dir(app_dir, REPO, "v1") / "tool-v1-linux-amd64"
    v2 = tag_dir(app_dir, REPO, "v2") / "tool-v2-linux-amd64"
    assert result.switch is not None and result.switch.shortcut_paths == ()
    assert _link(tmp_path).resolve() == v2
    assert v1.exists() and _record(app_dir, "v1")["link_paths"] == []

    switch(REPO, "v1")
    assert _link(tmp_path).resolve() == v1

    uninstall(REPO, yes=True)
    assert records(app_dir, REPO) == []
    assert not v1.exists() and not v2.exists()
    assert not _link(tmp_path).is_symlink()


def test_switch_between_an_archive_and_a_bare_executable(app_dir, tmp_path) -> None:
    install(archive(app_dir, REPO, "v1"), links=(("tool", "bin/tool"),))
    assert _desktop(tmp_path).exists()
    bare = install(_file(tmp_path / "src", "tool-linux-amd64", _elf()), tag="v2", **UNTRUSTED)
    assert bare.link_paths == ()  # another version is active: side by side

    info = switch(REPO, "v2")

    assert _link(tmp_path).resolve() == tag_dir(app_dir, REPO, "v2") / "tool-linux-amd64"
    assert info.shortcut_paths == ()
    assert not _desktop(tmp_path).exists()
    assert _record(app_dir, "v2")["shortcut_paths"] == []

    back = switch(REPO, "v1")

    executable = tag_dir(app_dir, REPO, "v1") / "bin" / "tool"
    assert _link(tmp_path).resolve() == executable
    assert back.shortcut_paths == (_desktop(tmp_path),)
    assert f'Exec="{executable}"' in _desktop(tmp_path).read_text()


def test_taken_shortcut_path_fails_the_switch_back_without_changes(app_dir, tmp_path) -> None:
    install(archive(app_dir, REPO, "v1"), links=(("tool", "bin/tool"),))
    install(_file(tmp_path / "src", "tool-linux-amd64", _elf()), tag="v2", **UNTRUSTED)
    switch(REPO, "v2")
    _file(_desktop(tmp_path).parent, _desktop(tmp_path).name, b"[Desktop Entry]\nName=other\n")
    before = records(app_dir, REPO)

    with pytest.raises(FileExistsError, match="not a launcher of github/acme/tool"):
        switch(REPO, "v1")

    assert records(app_dir, REPO) == before
    assert _link(tmp_path).resolve() == tag_dir(app_dir, REPO, "v2") / "tool-linux-amd64"


def test_uninstalling_the_active_archive_promotes_a_bare_executable(app_dir, tmp_path) -> None:
    install(_file(tmp_path / "src", "tool-linux-amd64", _elf()), tag="v1", no_links=True, **UNTRUSTED)
    install(archive(app_dir, REPO, "v2"), links=(("tool", "bin/tool"),))

    result = uninstall(REPO, tag="v2")

    assert result.promoted is not None and result.promoted.shortcut_paths == ()
    assert _link(tmp_path).resolve() == tag_dir(app_dir, REPO, "v1") / "tool-linux-amd64"
    assert not _desktop(tmp_path).exists()


# --- one-step installs and listing --------------------------------------------

V320 = {
    "asciinema-aarch64-apple-darwin": _macho(CPU_ARM64),
    "asciinema-aarch64-unknown-linux-gnu": _elf(EM_AARCH64),
    "asciinema-x86_64-apple-darwin": _macho(CPU_X86_64),
    "asciinema-x86_64-unknown-linux-gnu": _elf(EM_X86_64) + b"3.2.0",
    "asciinema-x86_64-unknown-linux-musl": _elf(EM_X86_64),
}


@responses.activate
def test_one_step_install_with_a_launcher(app_dir, tmp_path) -> None:
    serve_release(ASCIINEMA, "v3.2.0", V320)

    result = install_from_url(ASCIINEMA, links=(("asciinema", None),))

    installed = tag_dir(app_dir, ASCIINEMA, "v3.2.0") / "asciinema-x86_64-unknown-linux-gnu"
    assert result.install is not None and result.install.kind == "executable"
    assert _link(tmp_path, "asciinema").resolve() == installed
    assert os.access(installed, os.X_OK)


@responses.activate
def test_update_keeps_the_bare_executable_kind(app_dir, tmp_path) -> None:
    serve_release(ASCIINEMA, "v3.2.0", V320)
    install_from_url(ASCIINEMA, links=(("asciinema", None),))
    responses.reset()
    v321 = {
        "asciinema-x86_64-unknown-linux-gnu.tar.gz": b"not used",
        "asciinema-x86_64-unknown-linux-gnu": _elf(EM_X86_64) + b"3.2.1",
    }
    serve_release(ASCIINEMA, "v3.2.1", v321)

    result = install_from_url(ASCIINEMA, update=True)

    assert result.download.path.name == "asciinema-x86_64-unknown-linux-gnu"
    assert result.update is not None
    assert _link(tmp_path, "asciinema").resolve() == tag_dir(app_dir, ASCIINEMA, "v3.2.1") / "asciinema-x86_64-unknown-linux-gnu"
    assert _record(app_dir, "v3.2.0", ASCIINEMA)["link_paths"] == []


@responses.activate
def test_failed_check_after_download_keeps_the_file_with_a_retry_hint(app_dir, tmp_path) -> None:
    serve_release(REPO, "v1", {"tool-linux-amd64": b"#!/bin/sh\necho hi\n"})

    with pytest.raises(ValueError, match="not a Linux program") as exc:
        install_from_url(REPO, links=(("tool", None),))

    kept = tag_dir(app_dir, REPO, "v1") / "tool-linux-amd64"
    assert kept.exists()
    assert f"Downloaded file kept at {kept}" in exc.value.__notes__
    assert any(note.startswith("Retry with: gitnest install") for note in exc.value.__notes__)
    assert records(app_dir, REPO) == []
    assert not _link(tmp_path).exists()


def test_list_reports_downloaded_bare_executables(app_dir, tmp_path) -> None:
    _file(tag_dir(app_dir, REPO, "v1"), "tool-linux-amd64", _elf())
    _file(tag_dir(app_dir, REPO, "v2"), "notes", b"text\n")

    kinds = {
        tag.name: item.kind
        for provider in list_apps().providers
        for owner in provider.owners
        for repo in owner.repos
        for tag in repo.tags
        for item in tag.items
    }

    assert kinds == {"v1": "executable", "v2": "file"}
