from __future__ import annotations

from dataclasses import dataclass

import pytest
from packaging.tags import cpython_tags

from gitnest import platforms
from gitnest.platforms import (
    AssetPreferences,
    AssetSelectionError,
    Platform,
    SelectionInputs,
    detect_platform,
    normalize_arch,
    normalize_os,
    pick_asset,
    resolve_platform,
    select_assets,
    tokenize,
)

LINUX_GNU = Platform("linux", "x86_64", "gnu")
LINUX_MUSL = Platform("linux", "x86_64", "musl")
LINUX_ARM64 = Platform("linux", "arm64", "gnu")
WINDOWS = Platform("windows", "x86_64")
WINDOWS_ARM64 = Platform("windows", "arm64")
MACOS_ARM64 = Platform("macos", "arm64")
MACOS_X86_64 = Platform("macos", "x86_64")


@dataclass(frozen=True)
class Asset:
    name: str
    content_type: str | None = None


def _assets(*names: str) -> list[Asset]:
    return [Asset(name) for name in names]


def _sha(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(name for base in names for name in (base, f"{base}.sha256"))


UV = _sha(
    (
        "uv-aarch64-apple-darwin.tar.gz",
        "uv-aarch64-pc-windows-msvc.zip",
        "uv-aarch64-unknown-linux-gnu.tar.gz",
        "uv-aarch64-unknown-linux-musl.tar.gz",
        "uv-arm-unknown-linux-musleabihf.tar.gz",
        "uv-armv7-unknown-linux-gnueabihf.tar.gz",
        "uv-i686-pc-windows-msvc.zip",
        "uv-i686-unknown-linux-gnu.tar.gz",
        "uv-powerpc64le-unknown-linux-gnu.tar.gz",
        "uv-s390x-unknown-linux-gnu.tar.gz",
        "uv-x86_64-apple-darwin.tar.gz",
        "uv-x86_64-pc-windows-msvc.zip",
        "uv-x86_64-unknown-linux-gnu.tar.gz",
        "uv-x86_64-unknown-linux-musl.tar.gz",
        "source.tar.gz",
    )
) + ("dist-manifest.json", "sha256.sum", "uv-installer.sh", "uv-installer.ps1")

RIPGREP = _sha(
    (
        "ripgrep-14.1.1-aarch64-apple-darwin.tar.gz",
        "ripgrep-14.1.1-aarch64-unknown-linux-gnu.tar.gz",
        "ripgrep-14.1.1-armv7-unknown-linux-gnueabihf.tar.gz",
        "ripgrep-14.1.1-i686-pc-windows-msvc.zip",
        "ripgrep-14.1.1-i686-unknown-linux-gnu.tar.gz",
        "ripgrep-14.1.1-x86_64-apple-darwin.tar.gz",
        "ripgrep-14.1.1-x86_64-pc-windows-gnu.zip",
        "ripgrep-14.1.1-x86_64-pc-windows-msvc.zip",
        "ripgrep-14.1.1-x86_64-unknown-linux-musl.tar.gz",
        "ripgrep_14.1.1-1_amd64.deb",
    )
)

FD = (
    "fd-v10.2.0-aarch64-apple-darwin.tar.gz",
    "fd-v10.2.0-aarch64-pc-windows-msvc.zip",
    "fd-v10.2.0-aarch64-unknown-linux-gnu.tar.gz",
    "fd-v10.2.0-aarch64-unknown-linux-musl.tar.gz",
    "fd-v10.2.0-arm-unknown-linux-gnueabihf.tar.gz",
    "fd-v10.2.0-i686-pc-windows-msvc.zip",
    "fd-v10.2.0-i686-unknown-linux-gnu.tar.gz",
    "fd-v10.2.0-x86_64-apple-darwin.tar.gz",
    "fd-v10.2.0-x86_64-pc-windows-gnu.zip",
    "fd-v10.2.0-x86_64-pc-windows-msvc.zip",
    "fd-v10.2.0-x86_64-unknown-linux-gnu.tar.gz",
    "fd-v10.2.0-x86_64-unknown-linux-musl.tar.gz",
    "fd_10.2.0_amd64.deb",
    "fd_10.2.0_arm64.deb",
)

NEOVIM = (
    "nvim-linux64.tar.gz",
    "nvim-linux64.tar.gz.sha256sum",
    "nvim-macos-arm64.tar.gz",
    "nvim-macos-x86_64.tar.gz",
    "nvim-win64.msi",
    "nvim-win64.zip",
    "nvim.appimage",
    "nvim.appimage.sha256sum",
    "nvim.appimage.zsync",
)

TAURI = (
    "MyApp_1.2.0_amd64.AppImage",
    "MyApp_1.2.0_amd64.AppImage.sig",
    "MyApp_1.2.0_amd64.deb",
    "MyApp-1.2.0-1.x86_64.rpm",
    "MyApp_1.2.0_aarch64.dmg",
    "MyApp_1.2.0_x64.dmg",
    "MyApp_1.2.0_x64-setup.exe",
    "MyApp_1.2.0_x64_en-US.msi",
    "MyApp_aarch64.app.tar.gz",
    "MyApp_x64.app.tar.gz",
    "latest.json",
)

JOPLIN = (
    "Joplin-3.7.24.AppImage",
    "Joplin-3.7.24.dmg",
    "Joplin-3.7.24-arm64.DMG",
    "Joplin-Setup-3.7.24.exe",
    "Joplin-Setup-3.7.24.exe.blockmap",
    "JoplinPortable.exe",
    "latest.yml",
    "latest-linux.yml",
    "latest-mac.yml",
)

WHEELS = (
    "pkg-1.0-cp312-cp312-manylinux_2_28_x86_64.whl",
    "pkg-1.0-cp312-cp312-musllinux_1_2_x86_64.whl",
    "pkg-1.0-cp312-cp312-win_amd64.whl",
    "pkg-1.0-cp312-cp312-macosx_11_0_arm64.whl",
    "pkg-1.0.tar.gz",
)

FRIDA = tuple(
    f"frida-{name}"
    for name in (
        "barebone-agent-17.30.1-linux-x86_64.xz",
        "barebone-agent-17.30.1-win9x-x86.xz",
        "barebone-agent-17.30.1-winnt-x86.xz",
        "barebone-agent-17.30.1-winnt-x86_64.xz",
        "barebone-agent-17.30.1-xnu-arm64.xz",
        "core-devkit-17.30.1-qnx-armeabi.tar.xz",
        "core-devkit-17.30.1-tvos-arm64.tar.xz",
        "core-devkit-17.30.1-watchos-arm64.tar.xz",
        "gum-devkit-17.30.1-linux-x86_64.tar.xz",
        "gum-devkit-17.30.1-none-x86_64-softfloat_pic.tar.xz",
        "gum-devkit-17.30.1-prospero-x86_64.tar.xz",
        "server-17.30.1-linux-arm64.xz",
        "server-17.30.1-prospero-x86_64.xz",
        "v17.30.1-napi-v8-linux-x64.tar.gz",
    )
) + (
    "frida_17.30.1_appletvos-arm64.deb",
    "frida_17.30.1_iphoneos-arm.deb",
    "frida_17.30.1_iphoneos-arm64.deb",
)


def _select(names: tuple[str, ...], target: Platform, **kwargs: object) -> tuple[str, ...]:
    result = select_assets(_assets(*names), target, **kwargs)  # type: ignore[arg-type]
    return tuple(asset.name for asset in result.candidates)


@pytest.mark.parametrize(
    ("names", "target", "kwargs", "expected"),
    [
        (UV, LINUX_GNU, {}, ("uv-x86_64-unknown-linux-gnu.tar.gz",)),
        (UV, LINUX_MUSL, {}, ("uv-x86_64-unknown-linux-musl.tar.gz",)),
        (UV, LINUX_ARM64, {}, ("uv-aarch64-unknown-linux-gnu.tar.gz",)),
        (UV, WINDOWS, {}, ("uv-x86_64-pc-windows-msvc.zip",)),
        (UV, WINDOWS_ARM64, {}, ("uv-aarch64-pc-windows-msvc.zip",)),
        (UV, MACOS_ARM64, {}, ("uv-aarch64-apple-darwin.tar.gz",)),
        (UV, MACOS_X86_64, {}, ("uv-x86_64-apple-darwin.tar.gz",)),
        (UV, LINUX_GNU, {"filters": ["musl"]}, ("uv-x86_64-unknown-linux-musl.tar.gz",)),
        (RIPGREP, LINUX_GNU, {}, ("ripgrep-14.1.1-x86_64-unknown-linux-musl.tar.gz",)),
        (
            RIPGREP,
            WINDOWS,
            {},
            ("ripgrep-14.1.1-x86_64-pc-windows-gnu.zip", "ripgrep-14.1.1-x86_64-pc-windows-msvc.zip"),
        ),
        (RIPGREP, WINDOWS, {"filters": ["msvc"]}, ("ripgrep-14.1.1-x86_64-pc-windows-msvc.zip",)),
        (RIPGREP, MACOS_ARM64, {}, ("ripgrep-14.1.1-aarch64-apple-darwin.tar.gz",)),
        (FD, LINUX_MUSL, {}, ("fd-v10.2.0-x86_64-unknown-linux-musl.tar.gz",)),
        (FD, WINDOWS_ARM64, {}, ("fd-v10.2.0-aarch64-pc-windows-msvc.zip",)),
        (FD, Platform("linux", "armv7", "gnu"), {}, ("fd-v10.2.0-arm-unknown-linux-gnueabihf.tar.gz",)),
        (NEOVIM, LINUX_GNU, {}, ("nvim-linux64.tar.gz",)),
        (NEOVIM, LINUX_GNU, {"ext": ".AppImage"}, ("nvim.appimage",)),
        # Windows installers are handed off, so they are chosen only on request.
        (NEOVIM, WINDOWS, {}, ("nvim-win64.zip",)),
        (NEOVIM, WINDOWS, {"ext": ".msi"}, ("nvim-win64.msi",)),
        (NEOVIM, WINDOWS, {"ext": "zip"}, ("nvim-win64.zip",)),
        (NEOVIM, MACOS_ARM64, {}, ("nvim-macos-arm64.tar.gz",)),
        (TAURI, LINUX_GNU, {}, ("MyApp_1.2.0_amd64.AppImage",)),
        (TAURI, WINDOWS, {}, ()),
        (TAURI, WINDOWS, {"ext": ".msi"}, ("MyApp_1.2.0_x64_en-US.msi",)),
        (TAURI, WINDOWS, {"ext": ".exe"}, ("MyApp_1.2.0_x64-setup.exe",)),
        (TAURI, WINDOWS, {"pattern": "*setup*"}, ("MyApp_1.2.0_x64-setup.exe",)),
        (TAURI, WINDOWS, {"filters": ["setup"]}, ()),
        (JOPLIN, WINDOWS, {}, ("JoplinPortable.exe",)),
        (JOPLIN, WINDOWS, {"pattern": "*Setup*.exe"}, ("Joplin-Setup-3.7.24.exe",)),
        (JOPLIN, WINDOWS, {"ext": ".exe"}, ("Joplin-Setup-3.7.24.exe", "JoplinPortable.exe")),
        (JOPLIN, WINDOWS, {"filters": ["Setup"]}, ()),
        (JOPLIN, LINUX_GNU, {}, ("Joplin-3.7.24.AppImage",)),
        (TAURI, MACOS_ARM64, {}, ("MyApp_aarch64.app.tar.gz",)),
        (WHEELS, LINUX_GNU, {"ext": ".whl"}, ("pkg-1.0-cp312-cp312-manylinux_2_28_x86_64.whl",)),
        (WHEELS, LINUX_MUSL, {"ext": ".whl"}, ("pkg-1.0-cp312-cp312-musllinux_1_2_x86_64.whl",)),
        (WHEELS, WINDOWS, {"ext": ".whl"}, ("pkg-1.0-cp312-cp312-win_amd64.whl",)),
        (WHEELS, MACOS_ARM64, {"ext": ".whl"}, ("pkg-1.0-cp312-cp312-macosx_11_0_arm64.whl",)),
        (WHEELS, LINUX_GNU, {}, ("pkg-1.0-cp312-cp312-manylinux_2_28_x86_64.whl",)),
        (FRIDA, LINUX_GNU, {}, ("frida-v17.30.1-napi-v8-linux-x64.tar.gz",)),
        # iOS/tvOS packages are not Linux packages, although .deb implies Linux.
        (FRIDA, LINUX_ARM64, {"ext": ".deb"}, ()),
        (FRIDA, Platform("linux", "armv7", "gnu"), {"ext": ".deb"}, ()),
        # Console, bare-metal (none), and Apple builds never fall back to Linux.
        (FRIDA, LINUX_GNU, {"ext": ".xz", "filters": ["prospero"]}, ()),
        (FRIDA, LINUX_GNU, {"ext": ".tar.xz", "filters": ["gum-devkit", "^linux"]}, ()),
        (FRIDA, LINUX_ARM64, {"ext": ".tar.xz", "filters": ["os-arm64"]}, ()),
        (FRIDA, MACOS_ARM64, {"ext": ".xz", "filters": ["barebone"]}, ()),
        # winnt is Windows; win9x is not.
        (FRIDA, WINDOWS, {"ext": ".xz", "filters": ["barebone"]}, ("frida-barebone-agent-17.30.1-winnt-x86_64.xz",)),
        (
            FRIDA,
            Platform("windows", "x86"),
            {"ext": ".xz", "filters": ["barebone"]},
            ("frida-barebone-agent-17.30.1-winnt-x86.xz",),
        ),
    ],
)
def test_select_assets_from_real_release_names(names, target, kwargs, expected) -> None:
    assert _select(names, target, **kwargs) == expected


@pytest.mark.parametrize(
    ("name", "target", "expected"),
    [
        ("tool-x86_64-unknown-linux-gnu.tar.gz", LINUX_GNU, None),
        ("tool-x86_64-unknown-linux-musl.tar.gz", LINUX_GNU, None),
        ("tool-x86_64-unknown-linux-gnu.tar.gz", LINUX_MUSL, "built for gnu libc"),
        ("tool-i686-unknown-linux-gnu.tar.gz", LINUX_GNU, None),
        ("tool-aarch64-apple-darwin.tar.gz", LINUX_GNU, "built for macos"),
        ("fd_10.5.2_arm64.deb", LINUX_GNU, "built for arm64"),
        ("fd_10.5.2_amd64.deb", LINUX_GNU, None),
        ("frida-gum-devkit-17.30.0-windows-x86_64.exe", LINUX_GNU, "built for windows"),
        ("tool.exe", LINUX_GNU, "built for windows"),
        ("frida_17.30.1_iphoneos-arm64.deb", LINUX_ARM64, "built for ios"),
        ("17.30.0.zip", LINUX_GNU, None),
        ("hatchling-1.32.4-py3-none-any.whl", LINUX_GNU, None),
        ("pkg-1.0-cp312-cp312-win_amd64.whl", LINUX_GNU, "built for windows"),
        ("tool-i686-pc-windows-msvc.zip", WINDOWS, None),
        ("tool-x86_64-pc-windows-msvc.zip", WINDOWS_ARM64, None),
        ("tool-x86_64-apple-darwin.tar.gz", MACOS_ARM64, None),
        ("tool-aarch64-apple-darwin.tar.gz", MACOS_X86_64, "built for arm64"),
    ],
)
def test_platform_mismatch_judges_one_file(name: str, target: Platform, expected: str | None) -> None:
    assert platforms.platform_mismatch(name, target) == expected


def test_spec_multi_platform_tarballs() -> None:
    names = (
        "tool-x86_64-unknown-linux-gnu.tar.gz",
        "tool-aarch64-apple-darwin.tar.gz",
        "tool-x86_64-pc-windows-msvc.zip",
        "tool-x86_64-unknown-linux-gnu.tar.gz.sha256",
    )
    assert _select(names, LINUX_GNU) == ("tool-x86_64-unknown-linux-gnu.tar.gz",)


def test_darwin_is_not_windows() -> None:
    names = ("tool-darwin-amd64.tar.gz", "tool-windows-amd64.zip")
    assert _select(names, WINDOWS) == ("tool-windows-amd64.zip",)
    assert _select(names, MACOS_X86_64) == ("tool-darwin-amd64.tar.gz",)


def test_arm64_is_not_armv7() -> None:
    names = ("tool-linux-arm64.tar.gz", "tool-linux-armv7.tar.gz", "tool-linux-arm.tar.gz")
    assert _select(names, LINUX_ARM64) == ("tool-linux-arm64.tar.gz",)
    assert _select(names, Platform("linux", "armv7", "gnu")) == (
        "tool-linux-armv7.tar.gz",
        "tool-linux-arm.tar.gz",
    )


def test_extension_narrows_kind() -> None:
    names = ("App-x86_64.AppImage", "app-linux-x86_64.tar.gz")
    assert _select(names, LINUX_GNU) == names
    assert _select(names, LINUX_GNU, ext=".tar.gz") == ("app-linux-x86_64.tar.gz",)


def test_extension_matches_content_type() -> None:
    result = select_assets([Asset("tool-linux", "application/gzip")], LINUX_GNU, ext=".tar.gz")
    assert [asset.name for asset in result.candidates] == ["tool-linux"]


def test_asset_filters_include_and_exclude_case_insensitively() -> None:
    names = ("tool-linux-amd64.tar.gz", "tool-linux-amd64-debug.tar.gz")
    assert _select(names, LINUX_GNU, filters=["^DEBUG"]) == ("tool-linux-amd64.tar.gz",)
    assert _select(names, LINUX_GNU, filters=["Debug"]) == ("tool-linux-amd64-debug.tar.gz",)


def test_empty_asset_filter_is_rejected() -> None:
    with pytest.raises(ValueError, match="cannot be empty"):
        select_assets(_assets("tool.zip"), LINUX_GNU, filters=["^"])


def test_rosetta_fallback_and_universal_preference() -> None:
    assert _select(("tool-darwin-x86_64.tar.gz", "tool-linux-arm64.tar.gz"), MACOS_ARM64) == (
        "tool-darwin-x86_64.tar.gz",
    )
    assert _select(("tool-macos-universal.zip", "tool-macos-x86_64.zip"), MACOS_ARM64) == (
        "tool-macos-universal.zip",
    )


def test_windows_arm64_emulation_fallback() -> None:
    assert _select(("tool-windows-x64.zip", "tool-windows-x86.zip"), WINDOWS_ARM64) == ("tool-windows-x64.zip",)


def test_64_bit_preferred_over_32_bit_with_fallback() -> None:
    assert _select(("tool-linux-i686.tar.gz", "tool-linux-amd64.tar.gz"), LINUX_GNU) == ("tool-linux-amd64.tar.gz",)
    assert _select(("tool-linux-i686.tar.gz",), LINUX_GNU) == ("tool-linux-i686.tar.gz",)


def test_platform_neutral_assets_used_only_without_os_specific_match() -> None:
    names = ("tool-1.0-py3-none-any.whl", "tool.pyz")
    for target in (LINUX_GNU, WINDOWS, MACOS_ARM64):
        assert _select(names, target, ext=".whl") == ("tool-1.0-py3-none-any.whl",)
    assert _select(("tool.tar.gz", "tool-linux-amd64.tar.gz"), LINUX_GNU) == ("tool-linux-amd64.tar.gz",)


def test_musl_fallback_on_glibc_but_not_gnu_on_musl() -> None:
    assert _select(("tool-x86_64-unknown-linux-musl.tar.gz",), LINUX_GNU) == (
        "tool-x86_64-unknown-linux-musl.tar.gz",
    )
    assert _select(("tool-x86_64-unknown-linux-gnu.tar.gz",), LINUX_MUSL) == ()


def test_wheel_compatibility_with_running_interpreter(monkeypatch) -> None:
    tags = frozenset(cpython_tags(python_version=(3, 12), platforms=["manylinux_2_28_x86_64", "linux_x86_64"]))
    monkeypatch.setattr(platforms, "_interpreter_tags", lambda: tags)
    names = (
        "pkg-1.0-cp312-cp312-manylinux_2_28_x86_64.whl",
        "pkg-1.0-cp312-cp312-win_amd64.whl",
        "pkg-1.0-cp311-cp311-manylinux_2_28_x86_64.whl",
    )
    result = select_assets(_assets(*names), LINUX_GNU, ext=".whl", check_interpreter=True)
    assert [asset.name for asset in result.candidates] == ["pkg-1.0-cp312-cp312-manylinux_2_28_x86_64.whl"]
    reasons = {decision.name: decision.reason for decision in result.decisions}
    assert reasons["pkg-1.0-cp311-cp311-manylinux_2_28_x86_64.whl"] == "wheel tags are incompatible with this Python"


def test_unsupported_archive_formats_are_reported() -> None:
    result = select_assets(_assets("tool-linux-amd64.tar.xz", "tool-linux-arm64.tar.xz"), LINUX_GNU)
    assert result.candidates == ()
    with pytest.raises(AssetSelectionError) as exc:
        pick_asset(result)
    message = str(exc.value)
    assert "tool-linux-amd64.tar.xz: format .tar.xz is not supported for installation" in message
    assert "Formats gitnest cannot install yet: .tar.xz" in message
    assert "--asset-name" in message


def test_pick_asset_tie_without_chooser_lists_candidates() -> None:
    result = select_assets(_assets("tool-a.tar.gz", "tool-b.tar.gz"), LINUX_GNU)
    with pytest.raises(AssetSelectionError, match="Multiple release assets match") as exc:
        pick_asset(result)
    assert "tool-a.tar.gz" in str(exc.value)
    assert "tool-b.tar.gz" in str(exc.value)


def test_pick_asset_tie_uses_chooser() -> None:
    result = select_assets(_assets("tool-a.tar.gz", "tool-b.tar.gz"), LINUX_GNU)
    assert pick_asset(result, choose=lambda candidates: candidates[1]).name == "tool-b.tar.gz"


def test_no_match_with_extension_uses_extension_message() -> None:
    result = select_assets(_assets("tool.tar.gz"), LINUX_GNU, ext=".exe")
    assert not result.kind_matched
    with pytest.raises(AssetSelectionError, match="No release asset matches extension: .exe"):
        pick_asset(result)


def test_decisions_cover_every_asset() -> None:
    result = select_assets(_assets(*NEOVIM), LINUX_GNU)
    reasons = {decision.name: (decision.kept, decision.reason) for decision in result.decisions}
    assert reasons["nvim-linux64.tar.gz"] == (True, None)
    assert reasons["nvim-linux64.tar.gz.sha256sum"] == (False, "checksum or signature file")
    assert reasons["nvim-win64.msi"] == (False, "format .msi is not installable on linux")
    assert reasons["nvim-macos-arm64.tar.gz"] == (False, "built for macos")
    assert reasons["nvim.appimage"] == (False, "lower architecture priority than native assets")


def test_tokenize_keeps_x86_64_together() -> None:
    assert tokenize("tool-x86_64-unknown-linux-gnu.tar.gz") == ("tool", "x8664", "unknown", "linux", "gnu")
    assert "x8664" in tokenize("tool_linux_x86-64.zip")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("darwin", "macos"), ("Mac", "macos"), ("osx", "macos"), ("win", "windows"), ("linux", "linux")],
)
def test_normalize_os_aliases(value: str, expected: str) -> None:
    assert normalize_os(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("amd64", "x86_64"), ("x64", "x86_64"), ("AMD64", "x86_64"), ("aarch64", "arm64"), ("i686", "x86")],
)
def test_normalize_arch_aliases(value: str, expected: str) -> None:
    assert normalize_arch(value) == expected


def test_unknown_arch_lists_accepted_values() -> None:
    with pytest.raises(ValueError, match="Unknown architecture: sparc. Accepted values: x86_64"):
        normalize_arch("sparc")


def _probes(monkeypatch, *, system: str, machine: str, translated: bool = False, native=None, libc="gnu") -> None:
    monkeypatch.setattr(platforms, "_system", lambda: system)
    monkeypatch.setattr(platforms, "_machine", lambda: machine)
    monkeypatch.setattr(platforms, "_macos_translated", lambda: translated)
    monkeypatch.setattr(platforms, "_windows_native_machine", lambda: native)
    monkeypatch.setattr(platforms, "_linux_libc", lambda: libc)


def test_detect_linux_glibc(monkeypatch) -> None:
    _probes(monkeypatch, system="Linux", machine="x86_64")
    assert detect_platform() == Platform("linux", "x86_64", "gnu")


def test_detect_linux_musl_arm64(monkeypatch) -> None:
    _probes(monkeypatch, system="Linux", machine="aarch64", libc="musl")
    assert detect_platform() == Platform("linux", "arm64", "musl")


def test_detect_windows_amd64(monkeypatch) -> None:
    _probes(monkeypatch, system="Windows", machine="AMD64")
    assert detect_platform() == Platform("windows", "x86_64")


def test_detect_windows_arm64_under_x64_python(monkeypatch) -> None:
    _probes(monkeypatch, system="Windows", machine="AMD64", native="ARM64")
    assert detect_platform() == Platform("windows", "arm64")


def test_detect_macos_native_and_translated(monkeypatch) -> None:
    _probes(monkeypatch, system="Darwin", machine="arm64")
    assert detect_platform() == Platform("macos", "arm64")
    _probes(monkeypatch, system="Darwin", machine="x86_64", translated=True)
    assert detect_platform() == Platform("macos", "arm64")
    _probes(monkeypatch, system="Darwin", machine="x86_64")
    assert detect_platform() == Platform("macos", "x86_64")


def test_detect_unknown_host_suggests_overrides(monkeypatch) -> None:
    _probes(monkeypatch, system="Linux", machine="sparc64")
    with pytest.raises(ValueError, match="--arch"):
        detect_platform()


def test_resolve_platform_overrides(monkeypatch) -> None:
    _probes(monkeypatch, system="Linux", machine="x86_64", libc="musl")
    assert resolve_platform() == Platform("linux", "x86_64", "musl")
    assert resolve_platform("darwin", "aarch64") == Platform("macos", "arm64")
    assert resolve_platform(arch="arm64") == Platform("linux", "arm64", "musl")
    assert resolve_platform("linux", libc="glibc") == Platform("linux", "x86_64", "gnu")


def test_resolve_platform_linux_override_on_other_host_defaults_to_gnu(monkeypatch) -> None:
    _probes(monkeypatch, system="Darwin", machine="arm64")
    assert resolve_platform("linux") == Platform("linux", "arm64", "gnu")


def test_selection_inputs_round_trip() -> None:
    inputs = SelectionInputs(
        os="linux", arch="x86_64", libc="musl", ext=".tar.gz", filters=("musl",), source_url="u", pattern="*musl*"
    )
    assert SelectionInputs.from_record(inputs.as_record()) == inputs
    assert SelectionInputs.from_record(None) is None


def test_selection_inputs_without_pattern_key_load() -> None:
    inputs = SelectionInputs.from_record({"os": "linux", "arch": "x86_64", "filters": []})
    assert inputs is not None and inputs.pattern is None


# --- asset-name patterns ------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("*musl*.tar.gz", ".tar.gz"),
        ("*.deb", ".deb"),
        ("tool-[ab].zip", ".zip"),
        ("*.AppImage", ".appimage"),
        ("*musl*", None),
        ("tool-*-linux", None),
        ("*.tar.*", None),
    ],
)
def test_pattern_extension(pattern: str, expected: str | None) -> None:
    assert platforms.pattern_extension(pattern) == expected


@pytest.mark.parametrize(
    ("names", "target", "kwargs", "expected"),
    [
        (UV, LINUX_GNU, {"pattern": "*musl*.tar.gz"}, ("uv-x86_64-unknown-linux-musl.tar.gz",)),
        (UV, LINUX_GNU, {"pattern": "*MUSL*"}, ("uv-x86_64-unknown-linux-musl.tar.gz",)),
        (UV, LINUX_GNU, {"pattern": "*"}, ("uv-x86_64-unknown-linux-gnu.tar.gz",)),
        (UV, MACOS_ARM64, {"pattern": "uv-*-apple-darwin.tar.gz"}, ("uv-aarch64-apple-darwin.tar.gz",)),
        (RIPGREP, WINDOWS, {"pattern": "*msvc*"}, ("ripgrep-14.1.1-x86_64-pc-windows-msvc.zip",)),
        (NEOVIM, LINUX_GNU, {"pattern": "*.appimage"}, ("nvim.appimage",)),
    ],
)
def test_select_assets_with_patterns(names, target, kwargs, expected) -> None:
    assert _select(names, target, **kwargs) == expected


def test_pattern_does_not_override_the_platform() -> None:
    names = ("tool-darwin-arm64.tar.gz", "tool-linux-amd64.AppImage")
    result = select_assets(_assets(*names), LINUX_GNU, pattern="*.tar.gz")  # type: ignore[arg-type]
    assert result.candidates == ()
    reasons = {decision.name: decision.reason for decision in result.decisions}
    assert reasons["tool-linux-amd64.AppImage"] == "does not match pattern *.tar.gz"
    assert reasons["tool-darwin-arm64.tar.gz"] == "built for macos"
    with pytest.raises(AssetSelectionError, match=r"pattern \*\.tar\.gz"):
        pick_asset(result)
    assert _select(names, MACOS_ARM64, pattern="*.tar.gz") == ("tool-darwin-arm64.tar.gz",)


def test_pattern_sets_the_package_kind() -> None:
    result = select_assets(_assets(*PACKAGES), LINUX_GNU, pattern="*.deb", package_kinds=frozenset({".deb"}))  # type: ignore[arg-type]
    assert [asset.name for asset in result.candidates] == ["app_1.2.0_amd64.deb"]
    assert result.ext == ".deb"
    blocked = select_assets(
        _assets(*PACKAGES), LINUX_GNU, pattern="*.deb", package_kinds=frozenset(), check_explicit_packages=True  # type: ignore[arg-type]
    )
    assert blocked.candidates == ()


def test_pattern_without_kind_uses_preferences() -> None:
    names = ("tool-musl-x86_64.AppImage", "tool-x86_64-linux-musl.tar.gz", "tool-x86_64-linux-gnu.AppImage")
    result = _pref(names, LINUX_GNU, AssetPreferences(extensions=(".AppImage", ".tar.gz")), pattern="*musl*")
    assert [asset.name for asset in result.candidates] == ["tool-musl-x86_64.AppImage"]
    assert result.pattern == "*musl*"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("app-1.0.msi", True),
        ("APP-1.0.MSI", True),
        ("Joplin-Setup-3.7.24.exe", True),
        ("tool-installer.exe", True),
        ("Install-Tool.EXE", True),
        ("JoplinPortable.exe", False),
        ("rg.exe", False),
        ("setup.zip", False),
        ("setup-notes.txt", False),
    ],
)
def test_windows_installer_names(name, expected) -> None:
    assert platforms.is_windows_installer_name(name) is expected


def test_excluded_installers_carry_the_reason() -> None:
    result = select_assets(_assets(*JOPLIN), WINDOWS)
    reasons = {decision.name: decision.reason for decision in result.decisions}
    assert reasons["Joplin-Setup-3.7.24.exe"] == platforms.WINDOWS_INSTALLER_REASON
    assert "--ext .exe/.msi" in platforms.WINDOWS_INSTALLER_REASON
    assert "'*Setup*.exe'" in platforms.WINDOWS_INSTALLER_REASON
    assert reasons["JoplinPortable.exe"] is None


def test_only_installers_give_no_match_with_the_request_hint() -> None:
    result = select_assets(_assets("app-1.0.msi", "app-setup-1.0.exe", "app-1.0.tar.gz.sha256"), WINDOWS)
    assert result.candidates == ()
    with pytest.raises(AssetSelectionError) as exc:
        pick_asset(result)
    message = str(exc.value)
    assert "--ext .msi" in message
    assert "--ext .exe" in message
    assert f"app-1.0.msi: {platforms.WINDOWS_INSTALLER_REASON}" in message


def test_installer_filter_alone_does_not_request_installers() -> None:
    result = select_assets(_assets(*JOPLIN), WINDOWS, filters=["Setup"])
    assert result.candidates == ()
    assert platforms.WINDOWS_INSTALLER_HINT in platforms.no_match_message(result)


def test_preferred_msi_is_a_request() -> None:
    names = ("tool-x64.msi", "tool-windows-x64.zip")
    result = _pref(names, WINDOWS, AssetPreferences(extensions=(".msi", ".zip")))
    assert [asset.name for asset in result.candidates] == ["tool-x64.msi"]
    assert result.preference == ".msi"


def test_pattern_kind_replaces_preferences() -> None:
    names = ("tool-x86_64-linux.AppImage", "tool-x86_64-linux.tar.gz")
    result = _pref(names, LINUX_GNU, AssetPreferences(extensions=(".AppImage",)), pattern="*.tar.gz")
    assert [asset.name for asset in result.candidates] == ["tool-x86_64-linux.tar.gz"]
    assert result.preference is None


# --- configured preferences -------------------------------------------------


def _pref(names: tuple[str, ...], target: Platform, prefs: AssetPreferences, **kwargs: object):
    return select_assets(_assets(*names), target, preferences=prefs, **kwargs)  # type: ignore[arg-type]


def test_preferred_appimage_beats_native_tarball() -> None:
    result = _pref(NEOVIM, LINUX_GNU, AssetPreferences(extensions=(".AppImage", ".tar.gz")))
    assert [asset.name for asset in result.candidates] == ["nvim.appimage"]
    assert result.preference == ".appimage"
    reasons = {decision.name: decision.reason for decision in result.decisions}
    assert reasons["nvim-linux64.tar.gz"] == "not the preferred .appimage kind"


def test_preferred_kind_missing_falls_through_to_next_entry() -> None:
    names = ("tool-windows-x64.zip", "tool-linux-x64.tar.gz")
    result = _pref(names, WINDOWS, AssetPreferences(extensions=(".msi", ".zip")))
    assert [asset.name for asset in result.candidates] == ["tool-windows-x64.zip"]
    assert result.preference == ".zip"


def test_no_preference_fits_uses_default_selection() -> None:
    result = _pref(NEOVIM, MACOS_ARM64, AssetPreferences(extensions=(".zip",)))
    assert [asset.name for asset in result.candidates] == ["nvim-macos-arm64.tar.gz"]
    assert result.preference is None


def test_explicit_ext_replaces_extension_preferences() -> None:
    result = _pref(NEOVIM, LINUX_GNU, AssetPreferences(extensions=(".AppImage",)), ext=".tar.gz")
    assert [asset.name for asset in result.candidates] == ["nvim-linux64.tar.gz"]
    assert result.preference is None


def test_empty_preferences_match_default_selection() -> None:
    for names, target in ((UV, LINUX_GNU), (NEOVIM, WINDOWS), (TAURI, MACOS_ARM64)):
        assert _pref(names, target, AssetPreferences()).candidates == select_assets(_assets(*names), target).candidates


def test_kinds_not_selectable_on_os_are_ignored() -> None:
    result = _pref(NEOVIM, LINUX_GNU, AssetPreferences(extensions=(".exe", ".AppImage")))
    assert result.ignored_preferences == (".exe",)
    assert result.preference == ".appimage"


def test_preferences_never_select_unsupported_or_wrong_platform_assets() -> None:
    names = ("tool-linux-arm64.AppImage", "tool-linux-amd64.tar.gz")
    result = _pref(names, LINUX_GNU, AssetPreferences(extensions=(".AppImage",)))
    assert [asset.name for asset in result.candidates] == ["tool-linux-amd64.tar.gz"]
    assert result.preference is None


def test_msvc_variant_breaks_ripgrep_tie() -> None:
    result = _pref(RIPGREP, WINDOWS, AssetPreferences(variants=("msvc",)))
    assert [asset.name for asset in result.candidates] == ["ripgrep-14.1.1-x86_64-pc-windows-msvc.zip"]
    assert result.variant == "msvc"


def test_absent_variant_keeps_tie() -> None:
    result = _pref(("tool-a.tar.gz", "tool-b.tar.gz"), LINUX_GNU, AssetPreferences(variants=("msvc",)))
    assert len(result.candidates) == 2
    assert result.variant is None


def test_variant_matches_whole_tokens_only() -> None:
    names = ("tool-windows-x64-gnueabihf.zip", "tool-windows-x64-static.zip")
    result = _pref(names, WINDOWS, AssetPreferences(variants=("gnu",)))
    assert len(result.candidates) == 2
    assert result.variant is None


def test_variant_never_removes_a_sole_candidate() -> None:
    result = _pref(("tool-windows-gnu.zip",), WINDOWS, AssetPreferences(variants=("msvc",)))
    assert [asset.name for asset in result.candidates] == ["tool-windows-gnu.zip"]


def test_asset_preferences_normalize_values() -> None:
    prefs = AssetPreferences(extensions=("AppImage", ".TAR.GZ"), variants=(" MSVC ",))
    assert prefs.extensions == (".appimage", ".tar.gz")
    assert prefs.variants == ("msvc",)


# --- system package kinds ---------------------------------------------------

PACKAGES = ("app_1.2.0_amd64.deb", "app-1.2.0-1.x86_64.rpm", "app-1.2.0-x86_64.AppImage", "app_1.2.0_arm64.deb")
DEB_FIRST = AssetPreferences(extensions=(".deb", ".AppImage"))


@pytest.mark.parametrize(
    ("release", "tools", "expected"),
    [
        ('ID=ubuntu\nID_LIKE=debian\n', {"dpkg-deb", "dpkg-query", "apt"}, "debian"),
        ('ID=debian\n', {"dpkg-deb", "dpkg-query", "apt"}, "debian"),
        ('ID="linuxmint"\nID_LIKE="ubuntu debian"\n', {"dpkg-deb", "dpkg-query", "apt"}, "debian"),
        ('ID=fedora\n', {"rpm", "dnf"}, "fedora"),
        ('ID="rocky"\nID_LIKE="rhel centos fedora"\n', {"rpm", "dnf"}, "fedora"),
        ('ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"\n', {"rpm", "zypper"}, "suse"),
        ('ID=endeavouros\nID_LIKE=arch\n', {"dpkg-deb", "dpkg-query", "apt", "rpm"}, None),
        ('ID=ubuntu\n', {"dpkg-deb"}, None),
    ],
)
def test_detect_linux_family(monkeypatch, release, tools, expected) -> None:
    values = dict(line.split("=", 1) for line in release.strip().splitlines())
    monkeypatch.setattr(platforms, "_os_release", lambda: {k: v.strip('"') for k, v in values.items()})
    monkeypatch.setattr(platforms, "_which", lambda name: f"/usr/bin/{name}" if name in tools else None)
    assert platforms.detect_linux_family() == expected


def test_os_release_missing_means_no_family(monkeypatch) -> None:
    monkeypatch.setattr(platforms, "_os_release", dict)
    assert platforms.detect_linux_family() is None


def test_host_package_kinds(monkeypatch) -> None:
    monkeypatch.setattr(platforms, "_system", lambda: "Linux")
    monkeypatch.setattr(platforms, "detect_linux_family", lambda: "suse")
    assert platforms.host_package_kinds() == frozenset({".rpm"})
    monkeypatch.setattr(platforms, "_system", lambda: "Windows")
    assert platforms.host_package_kinds() == frozenset()


def test_preferred_deb_selected_on_debian_family() -> None:
    result = _pref(PACKAGES, LINUX_GNU, DEB_FIRST, package_kinds=frozenset({".deb"}))
    assert [asset.name for asset in result.candidates] == ["app_1.2.0_amd64.deb"]
    assert result.preference == ".deb"


def test_preferred_deb_skipped_on_arch_with_note() -> None:
    result = _pref(PACKAGES, LINUX_GNU, DEB_FIRST, package_kinds=frozenset())
    assert [asset.name for asset in result.candidates] == ["app-1.2.0-x86_64.AppImage"]
    assert result.preference == ".appimage"
    assert result.preference_notes == (".deb skipped: .deb packages need a Debian-family system (apt)",)


def test_packages_never_chosen_implicitly() -> None:
    result = select_assets(_assets(*PACKAGES), LINUX_GNU, package_kinds=frozenset({".deb", ".rpm"}))
    assert [asset.name for asset in result.candidates] == ["app-1.2.0-x86_64.AppImage"]
    reasons = {decision.name: decision.reason for decision in result.decisions}
    assert reasons["app_1.2.0_amd64.deb"] == "format .deb is not installable on linux"


def test_explicit_deb_for_download_skips_host_check() -> None:
    result = select_assets(_assets(*PACKAGES), LINUX_GNU, ext=".deb", package_kinds=frozenset())
    assert [asset.name for asset in result.candidates] == ["app_1.2.0_amd64.deb"]


def test_explicit_deb_for_install_on_arch_matches_nothing() -> None:
    result = select_assets(
        _assets(*PACKAGES), LINUX_GNU, ext=".deb", package_kinds=frozenset(), check_explicit_packages=True
    )
    assert result.candidates == ()
    assert result.kind_matched
    reasons = {decision.name: decision.reason for decision in result.decisions}
    assert reasons["app_1.2.0_amd64.deb"] == ".deb packages need a Debian-family system (apt)"
    with pytest.raises(AssetSelectionError, match="Debian-family"):
        pick_asset(result)


def test_rpm_selected_by_preference_and_noarch_is_neutral() -> None:
    result = _pref(
        ("app-1.2.0-1.noarch.rpm", "app-1.2.0-x86_64.AppImage"),
        LINUX_GNU,
        AssetPreferences(extensions=(".rpm",)),
        package_kinds=frozenset({".rpm"}),
    )
    assert [asset.name for asset in result.candidates] == ["app-1.2.0-1.noarch.rpm"]


def test_package_preferences_ignored_off_linux() -> None:
    result = _pref(TAURI, WINDOWS, AssetPreferences(extensions=(".deb", ".msi")), package_kinds=frozenset())
    assert result.ignored_preferences == (".deb",)
    assert result.preference == ".msi"


# --- bare executables -------------------------------------------------------

ASCIINEMA = (  # github/asciinema/asciinema v3.2.1
    "asciinema-aarch64-apple-darwin",
    "asciinema-aarch64-unknown-linux-gnu",
    "asciinema-x86_64-apple-darwin",
    "asciinema-x86_64-unknown-linux-gnu",
    "asciinema-x86_64-unknown-linux-musl",
)


def _reasons(result) -> dict[str, str | None]:
    return {decision.name: decision.reason for decision in result.decisions}


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("asciinema-x86_64-unknown-linux-gnu", True),
        ("tool-1.2.3-linux-amd64", True),
        ("tool-linux-amd64-v1.2", True),
        ("LICENSE", True),
        ("tool-linux-amd64.tar.gz", False),
        ("libtool-linux-x86_64.so", False),
        ("ext-linux-x64.vsix", False),
        ("disk-linux.img", False),
        ("tool-linux.", False),
        ("tool.AppImage", False),
    ],
)
def test_bare_names(name: str, expected: bool) -> None:
    assert platforms.is_bare_name(name) is expected


@pytest.mark.parametrize(
    ("names", "target", "kwargs", "expected"),
    [
        (ASCIINEMA, LINUX_GNU, {}, ("asciinema-x86_64-unknown-linux-gnu",)),
        (ASCIINEMA, LINUX_MUSL, {}, ("asciinema-x86_64-unknown-linux-musl",)),
        (ASCIINEMA, LINUX_ARM64, {}, ("asciinema-aarch64-unknown-linux-gnu",)),
        (ASCIINEMA, MACOS_ARM64, {}, ("asciinema-aarch64-apple-darwin",)),
        (ASCIINEMA, MACOS_X86_64, {}, ("asciinema-x86_64-apple-darwin",)),
        (ASCIINEMA, WINDOWS, {}, ()),
        (ASCIINEMA, LINUX_GNU, {"pattern": "*-linux-musl"}, ("asciinema-x86_64-unknown-linux-musl",)),
        (ASCIINEMA, LINUX_GNU, {"ext": "EXECUTABLE"}, ("asciinema-x86_64-unknown-linux-gnu",)),
        (("tool-linux-amd64.tar.gz", "tool-linux-amd64"), LINUX_GNU, {}, ("tool-linux-amd64.tar.gz",)),
        (("tool-linux-amd64.tar.gz", "tool-linux-amd64"), LINUX_GNU, {"ext": "executable"}, ("tool-linux-amd64",)),
        (("tool-linux-amd64", "tool-darwin-arm64", "completions.tar.gz"), LINUX_GNU, {}, ("tool-linux-amd64",)),
        (("tool-linux-386.tar.gz", "tool-linux-amd64"), LINUX_GNU, {}, ("tool-linux-amd64",)),
        (("tool-x86_64-apple-darwin.tar.gz", "tool-aarch64-apple-darwin"), MACOS_ARM64, {}, ("tool-aarch64-apple-darwin",)),
        (("tool-x86_64-linux-musl.tar.gz", "tool-x86_64-linux-gnu"), LINUX_GNU, {}, ("tool-x86_64-linux-gnu",)),
        (("tool-1.2.3-linux-amd64",), LINUX_GNU, {}, ("tool-1.2.3-linux-amd64",)),
        (("tool-x86_64", "LICENSE"), LINUX_GNU, {"pattern": "tool-*"}, ("tool-x86_64",)),
        (("tool-x86_64", "tool-linux-amd64"), LINUX_GNU, {"pattern": "tool-*"}, ("tool-linux-amd64",)),
        (("LICENSE", "install", "tool.sha256", "libtool-linux-x86_64.so"), LINUX_GNU, {}, ()),
        (("LICENSE", "tool-x86_64"), LINUX_GNU, {"ext": "executable"}, ()),
    ],
)
def test_select_bare_executables(names, target, kwargs, expected) -> None:
    assert _select(names, target, **kwargs) == expected


def test_archive_wins_a_tie_with_a_bare_executable() -> None:
    result = select_assets(_assets("tool-linux-amd64.tar.gz", "tool-linux-amd64"), LINUX_GNU)
    assert _reasons(result)["tool-linux-amd64"] == platforms.BARE_TIE_REASON


def test_names_that_are_not_bare_executables_are_explained() -> None:
    result = select_assets(_assets("LICENSE", "install", "tool.sha256", "libtool-linux-x86_64.so"), LINUX_GNU)
    reasons = _reasons(result)
    assert reasons["LICENSE"] == platforms.BARE_NO_OS_REASON
    assert reasons["install"] == platforms.BARE_NO_OS_REASON
    assert reasons["libtool-linux-x86_64.so"] == "no installable file extension"


def test_preferred_bare_executable() -> None:
    names = ("tool-linux-amd64.tar.gz", "tool-linux-amd64")
    result = _pref(names, LINUX_GNU, AssetPreferences(extensions=("executable", ".tar.gz")))
    assert [asset.name for asset in result.candidates] == ["tool-linux-amd64"]
    assert result.preference == "executable"
    assert _reasons(result)["tool-linux-amd64.tar.gz"] == "not the preferred executable kind"


def test_executable_preference_ignored_on_windows() -> None:
    result = _pref(("tool-windows-x64.zip",), WINDOWS, AssetPreferences(extensions=("executable", ".zip")))
    assert result.ignored_preferences == ("executable",)
    assert result.preference == ".zip"


def test_executable_kind_on_windows_names_exe_files() -> None:
    result = select_assets(_assets(*ASCIINEMA), WINDOWS, ext="executable")
    assert result.candidates == ()
    message = platforms.no_match_message(result)
    assert message.startswith("No release asset is a bare executable")
    assert platforms.BARE_WINDOWS_HINT in message
    assert _reasons(result)["asciinema-x86_64-unknown-linux-gnu"] == "bare executables do not run on windows"


def test_executable_kind_normalizes_without_a_dot() -> None:
    assert platforms.normalize_ext(" Executable ") == "executable"
    assert AssetPreferences(extensions=("EXECUTABLE",)).extensions == ("executable",)


def test_existing_fixtures_select_the_same_assets_with_bare_executables_known() -> None:
    for names, target in ((UV, LINUX_GNU), (RIPGREP, LINUX_MUSL), (FD, MACOS_ARM64), (NEOVIM, LINUX_GNU), (TAURI, WINDOWS)):
        result = select_assets(_assets(*names), target)
        assert all(platforms.asset_extension(asset.name) is not None for asset in result.candidates)
