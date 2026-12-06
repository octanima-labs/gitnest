"""Asset selection against real release asset lists, through download --dry-run (no downloads)."""

from __future__ import annotations

import re

import pytest
from conftest import (
    FD,
    FRIDA,
    FRIDA_TAG,
    HATCH,
    HATCHLING_OLD,
    NVIM,
    NVIM_OLD,
    conf,
    dry_run,
    gitnest,
)

F = f"{FRIDA}/{FRIDA_TAG}"
FD_TAG = "v10.5.1"
V = FRIDA_TAG
URL = "https://github.com/frida/frida"


@pytest.mark.parametrize(
    ("args", "platform", "selected"),
    [
        pytest.param([F], "linux/x86_64/gnu", f"frida-v{V}-napi-v8-linux-x64.tar.gz", id="host"),
        pytest.param([F, "--arch", "arm64"], "linux/arm64/gnu", f"frida-v{V}-napi-v8-linux-arm64.tar.gz", id="arm64"),
        pytest.param([F, "--arch", "armv7"], "linux/armv7/gnu", f"frida-v{V}-napi-v8-linux-armv7l.tar.gz", id="armv7"),
        pytest.param([F, "--arch", "x86"], "linux/x86/gnu", f"frida-v{V}-napi-v8-linux-ia32.tar.gz", id="x86"),
        pytest.param(
            [F, "--os", "macos", "--arch", "arm64"], "macos/arm64/None", f"frida-v{V}-napi-v8-darwin-arm64.tar.gz",
            id="macos-arm64",
        ),
        pytest.param(
            [F, "--os", "windows", "--asset-name", "gum-devkit"], "windows/x86_64/None",
            f"frida-gum-devkit-{V}-windows-x86_64.exe", id="windows-filter",
        ),
        pytest.param(
            [F, "--ext", ".tar.xz", "--asset-name", "gum-devkit"], "linux/x86_64/gnu",
            f"frida-gum-devkit-{V}-linux-x86_64.tar.xz", id="unsupported-ext-explicit",
        ),
        pytest.param(
            [F, "--ext", ".xz", "--asset-name", "portal"], "linux/x86_64/gnu", f"frida-portal-{V}-linux-x86_64.xz",
            id="xz-gnu-before-musl",
        ),
        pytest.param(
            [f"{F}/frida-portal-*-musl.xz"], "linux/x86_64/gnu", f"frida-portal-{V}-linux-x86_64-musl.xz",
            id="pattern-musl",
        ),
        pytest.param([f"{URL}/releases/tag/{V}"], "linux/x86_64/gnu", f"frida-v{V}-napi-v8-linux-x64.tar.gz", id="tag-url"),
        pytest.param([f"{URL}/tree/{V}"], "linux/x86_64/gnu", f"frida-v{V}-napi-v8-linux-x64.tar.gz", id="tree-url"),
        pytest.param([f"{FD}/{FD_TAG}"], "linux/x86_64/gnu", f"fd-{FD_TAG}-x86_64-unknown-linux-gnu.tar.gz", id="fd-gnu"),
        pytest.param(
            [f"{FD}/{FD_TAG}", "--asset-name", "musl"], "linux/x86_64/gnu",
            f"fd-{FD_TAG}-x86_64-unknown-linux-musl.tar.gz", id="fd-musl-filter",
        ),
        pytest.param([f"{FD}/{FD_TAG}/.deb"], "linux/x86_64/gnu", "fd_10.5.1_amd64.deb", id="fd-deb-not-musl"),
        pytest.param(
            [f"{FD}/{FD_TAG}", "--os", "windows"], "windows/x86_64/None", f"fd-{FD_TAG}-x86_64-pc-windows-msvc.zip",
            id="fd-windows-msvc-variant",
        ),
        pytest.param(
            [f"{FD}/{FD_TAG}", "--os", "macos"], "macos/x86_64/None", f"fd-{FD_TAG}-x86_64-apple-darwin.tar.gz",
            id="fd-macos",
        ),
        pytest.param(
            [f"{HATCH}/{HATCHLING_OLD}/.whl"], "linux/x86_64/gnu", "hatchling-1.32.4-py3-none-any.whl",
            id="prefixed-tag-wheel",
        ),
    ],
)
def test_selected(args: list[str], platform: str, selected: str) -> None:
    report = dry_run(*args)
    assert report["result"] == "selected"
    assert report["selected"] == selected
    p = report["platform"]
    assert f"{p['os']}/{p['arch']}/{p['libc']}" == platform


@pytest.mark.parametrize(
    ("args", "candidates"),
    [
        pytest.param(
            [F, "--os", "windows"],
            [f"frida-{kit}-devkit-{V}-windows-x86_64.exe" for kit in ("core", "gum", "gumjs")],
            id="frida-windows-devkits",
        ),
        pytest.param(
            [F, "--ext", ".tar.xz"],
            [*(f"frida-{kit}-devkit-{V}-linux-x86_64.tar.xz" for kit in ("core", "gum", "gumjs")),
             f"frida-qml-{V}-linux-x86_64.tar.xz"],
            id="frida-tar-xz",
        ),
        pytest.param(
            [f"{NVIM}/{NVIM_OLD}"], ["nvim-linux-x86_64.appimage", "nvim-linux-x86_64.tar.gz"], id="nvim-kinds",
        ),
        pytest.param(
            [f"{HATCH}/{HATCHLING_OLD}"], ["hatchling-1.32.4-py3-none-any.whl", "hatchling-1.32.4.tar.gz"],
            id="wheel-vs-sdist",
        ),
    ],
)
def test_ambiguous(args: list[str], candidates: list[str]) -> None:
    report = dry_run(*args)
    assert report["result"] == "ambiguous"
    assert sorted(report["candidates"]) == sorted(candidates)


def test_ambiguity_fails_without_a_terminal() -> None:
    result = gitnest("download", f"{NVIM}/{NVIM_OLD}", expect=1)
    assert "nvim-linux-x86_64.appimage" in result.stderr


def test_no_match_for_ios_only_debs() -> None:
    report = dry_run(F, "--ext", ".deb")
    assert report["result"] == "no_match"
    excluded = {asset["name"] for asset in report["assets"] if asset["status"] == "excluded"}
    assert f"frida_{V}_iphoneos-arm64.deb" in excluded


# Frida names for Apple devices, consoles, legacy Windows, and bare metal.
@pytest.mark.parametrize(
    "args",
    [
        pytest.param([F, "--ext", ".deb", "--arch", "armv7"], id="iphoneos-deb"),
        pytest.param([F, "--ext", ".deb", "--arch", "arm64"], id="appletvos-iphoneos-deb"),
        pytest.param([F, "--ext", ".xz", "--asset-name", "prospero"], id="prospero"),
        pytest.param([F, "--ext", ".tar.xz", "--asset-name", "tvos", "--arch", "arm64"], id="tvos"),
        pytest.param(
            [F, "--ext", ".tar.xz", "--asset-name", "gum-devkit", "--asset-name", "^linux", "--asset-name", "^android"],
            id="none-and-prospero",
        ),
    ],
)
def test_foreign_os_assets_never_match_linux(args: list[str]) -> None:
    report = dry_run(*args)
    assert report["result"] == "no_match", report["candidates"]


def test_release_without_assets() -> None:
    assert dry_run(f"{FD}/v10.4.0")["result"] == "no_match"
    assert dry_run(f"{FD}/v10.4.0/.zip")["result"] == "source_archive"


def test_pattern_without_match_has_no_source_archive_fallback() -> None:
    report = dry_run(f"{F}/*.zip")
    assert report["result"] == "no_match"
    assert report["source_url"] is None


def test_unsupported_formats_are_excluded_by_default() -> None:
    reasons = {asset["name"]: asset.get("reason") for asset in dry_run(F)["assets"]}
    assert reasons[f"frida-server-{V}-linux-x86_64.xz"] == "format .xz is not supported for installation"
    assert reasons[f"frida-core-devkit-{V}-linux-x86_64.tar.xz"] == (
        "format .tar.xz is not supported for installation"
    )


@pytest.mark.parametrize(
    ("args", "result", "ext"),
    [
        pytest.param([f"{F}/.zip"], "source_archive", ".zip", id="zip-falls-back"),
        pytest.param([f"{URL}/archive/refs/tags/{V}.tar.gz"], "source_archive", ".tar.gz", id="archive-url"),
    ],
)
def test_source_archive(args: list[str], result: str, ext: str) -> None:
    report = dry_run(*args)
    assert report["result"] == result
    assert report["source_url"] == f"{URL}/archive/refs/tags/{V}{ext}"


def test_tar_gz_selector_prefers_a_release_asset_over_the_source_archive() -> None:
    report = dry_run(f"{F}/.tar.gz")
    assert report["result"] == "selected"
    assert report["selected"] == f"frida-v{V}-napi-v8-linux-x64.tar.gz"


def test_exact_asset_url() -> None:
    name = f"frida-portal-{V}-linux-x86_64.xz"
    report = dry_run(f"{URL}/releases/download/{V}/{name}")
    assert (report["result"], report["selected"]) == ("exact", name)


@pytest.mark.parametrize("target", [f"{URL}/releases/latest", URL, FRIDA])
def test_latest_release_targets(target: str) -> None:
    report = dry_run(target)  # follows upstream: only the naming scheme is pinned
    assert re.fullmatch(r"\d+\.\d+\.\d+", report["release"])
    assert report["selected"] == f"frida-v{report['release']}-napi-v8-linux-x64.tar.gz"


def test_preferences_pick_the_appimage() -> None:
    with conf({"assets": {"linux": {"preferred_extensions": [".AppImage"]}}}):
        report = dry_run(f"{NVIM}/{NVIM_OLD}")
    assert (report["result"], report["selected"], report["preference"]) == (
        "selected", "nvim-linux-x86_64.appimage", ".appimage",
    )


def test_ext_replaces_preferences() -> None:
    with conf({"assets": {"linux": {"preferred_extensions": [".AppImage"]}}}):
        report = dry_run(f"{NVIM}/{NVIM_OLD}", "--ext", ".tar.gz")
    assert report["selected"] == "nvim-linux-x86_64.tar.gz"


def test_invalid_preferences_are_rejected() -> None:
    with conf({"assets": {"bogus": {}}}):
        result = gitnest("download", "--dry-run", f"{NVIM}/{NVIM_OLD}", expect=1)
    assert "assets.bogus" in result.stderr


@pytest.mark.parametrize(
    ("args", "message"),
    [
        pytest.param(
            [f"{URL}/releases/download/{V}/frida-portal-{V}-linux-x86_64.xz", "--ext", ".xz"],
            "--ext cannot be used with a URL that names a file", id="ext-with-asset-url",
        ),
        pytest.param([f"{URL}/commit/{'a' * 40}"], "Commit URLs cannot be downloaded", id="commit-url"),
        pytest.param([f"{F}/.zip", "--ext", ".zip"], "its selector already sets the asset kind", id="selector-and-ext"),
        pytest.param(["frida/frida"], "Did you mean github/frida/frida?", id="missing-provider"),
        pytest.param(["direct/frida/frida/1.0"], "gitnest install --untrusted --from direct/frida/frida/TAG", id="direct"),
        pytest.param(["gitea/frida/frida/1.0"], "not implemented for provider", id="gitea"),
        pytest.param([f"{FRIDA}/does-not-exist"], "Not found on github", id="unknown-tag"),
    ],
)
def test_rejected_targets(args: list[str], message: str) -> None:
    result = gitnest("download", "--dry-run", *args, expect=1)
    assert message in result.stderr
