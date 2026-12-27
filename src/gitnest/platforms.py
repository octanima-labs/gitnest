"""Host platform detection and release asset selection.

Selection is a pure function of the release assets, a target :class:`Platform`,
and the user's narrowing options, so it can be tested with plain asset names.
"""

from __future__ import annotations

import os
import platform as _platform
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Generic, Protocol, TypeVar

from packaging.tags import Tag, sys_tags
from packaging.utils import InvalidWheelFilename, parse_wheel_filename

OS_LINUX = "linux"
OS_WINDOWS = "windows"
OS_MACOS = "macos"
OS_VALUES = (OS_LINUX, OS_WINDOWS, OS_MACOS)

ARCH_X86_64 = "x86_64"
ARCH_ARM64 = "arm64"
ARCH_X86 = "x86"
ARCH_ARMV7 = "armv7"
ARCH_VALUES = (ARCH_X86_64, ARCH_ARM64, ARCH_X86, ARCH_ARMV7)

LIBC_GNU = "gnu"
LIBC_MUSL = "musl"
LIBC_VALUES = (LIBC_GNU, LIBC_MUSL)

OS_ALIASES = {
    "linux": OS_LINUX,
    "windows": OS_WINDOWS,
    "win": OS_WINDOWS,
    "win32": OS_WINDOWS,
    "win64": OS_WINDOWS,
    "macos": OS_MACOS,
    "macosx": OS_MACOS,
    "darwin": OS_MACOS,
    "mac": OS_MACOS,
    "osx": OS_MACOS,
}
ARCH_ALIASES = {
    "x86_64": ARCH_X86_64,
    "x86-64": ARCH_X86_64,
    "amd64": ARCH_X86_64,
    "x64": ARCH_X86_64,
    "arm64": ARCH_ARM64,
    "aarch64": ARCH_ARM64,
    "armv8": ARCH_ARM64,
    "x86": ARCH_X86,
    "i386": ARCH_X86,
    "i486": ARCH_X86,
    "i586": ARCH_X86,
    "i686": ARCH_X86,
    "386": ARCH_X86,
    "ia32": ARCH_X86,
    "armv7": ARCH_ARMV7,
    "armv7l": ARCH_ARMV7,
    "armhf": ARCH_ARMV7,
    "arm": ARCH_ARMV7,
}
LIBC_ALIASES = {"gnu": LIBC_GNU, "glibc": LIBC_GNU, "musl": LIBC_MUSL}

# Tokens found in release asset names. Values outside OS_VALUES/ARCH_VALUES name
# platforms gitnest does not target; they only serve to exclude assets. These alias and
# token tables are the only place to extend platform recognition.
_NAME_OS_TOKENS = {
    "linux": OS_LINUX,
    "linux64": OS_LINUX,
    "linux32": OS_LINUX,
    "windows": OS_WINDOWS,
    "win": OS_WINDOWS,
    "win32": OS_WINDOWS,
    "win64": OS_WINDOWS,
    "mingw": OS_WINDOWS,
    "mingw32": OS_WINDOWS,
    "mingw64": OS_WINDOWS,
    "msvc": OS_WINDOWS,
    "winnt": OS_WINDOWS,
    "macos": OS_MACOS,
    "macosx": OS_MACOS,
    "darwin": OS_MACOS,
    "mac": OS_MACOS,
    "osx": OS_MACOS,
    "apple": OS_MACOS,
    "iphoneos": "ios",
    "appletvos": "tvos",
    **{
        name: name
        for name in (
            # Apple devices and kernel, legacy Windows, consoles, and bare metal
            # (Rust *-none-* targets) are never this machine's OS.
            "tvos",
            "watchos",
            "xnu",
            "win9x",
            "qnx",
            "prospero",
            "none",
            "freebsd",
            "netbsd",
            "openbsd",
            "dragonfly",
            "dragonflybsd",
            "android",
            "illumos",
            "solaris",
            "sunos",
            "aix",
            "ios",
            "plan9",
            "haiku",
            "wasi",
        )
    },
}
_VERSIONED_MACOS_TOKEN = re.compile(r"(?:macos|macosx|osx|darwin)\d+")
_NAME_IMPLIED_ARCH = {
    "linux64": ARCH_X86_64,
    "linux32": ARCH_X86,
    "win64": ARCH_X86_64,
    "win32": ARCH_X86,
}
_X86_64_PLACEHOLDER = "x8664"
_X86_64_PATTERN = re.compile(r"x86[-_]64")
_NAME_ARCH_TOKENS = {
    _X86_64_PLACEHOLDER: ARCH_X86_64,
    "amd64": ARCH_X86_64,
    "x64": ARCH_X86_64,
    "arm64": ARCH_ARM64,
    "arm64e": ARCH_ARM64,
    "aarch64": ARCH_ARM64,
    "armv8": ARCH_ARM64,
    "x86": ARCH_X86,
    "i386": ARCH_X86,
    "i486": ARCH_X86,
    "i586": ARCH_X86,
    "i686": ARCH_X86,
    "386": ARCH_X86,
    "ia32": ARCH_X86,
    "armv7": ARCH_ARMV7,
    "armv7l": ARCH_ARMV7,
    "armv7a": ARCH_ARMV7,
    "armhf": ARCH_ARMV7,
    "arm": ARCH_ARMV7,
    **{
        name: name
        for name in (
            "armv5",
            "armv6",
            "armv6l",
            "armel",
            "mips",
            "mipsel",
            "mips64",
            "mips64el",
            "mips64le",
            "ppc",
            "ppc64",
            "ppc64le",
            "powerpc",
            "powerpc64",
            "powerpc64le",
            "s390x",
            "riscv64",
            "riscv64gc",
            "loong64",
            "loongarch64",
            "sparc64",
            "wasm",
            "wasm32",
        )
    },
}
_NAME_LIBC_TOKENS = {
    "gnu": LIBC_GNU,
    "glibc": LIBC_GNU,
    "gnueabi": LIBC_GNU,
    "gnueabihf": LIBC_GNU,
    "musl": LIBC_MUSL,
    "musleabi": LIBC_MUSL,
    "musleabihf": LIBC_MUSL,
}
_UNIVERSAL_TOKENS = {"universal", "universal2", "fat"}
_TOKEN_SPLIT = re.compile(r"[-_.\s+]+")

COMPOUND_ASSET_EXTENSIONS = (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst")
KNOWN_ASSET_EXTENSIONS = {
    ".tgz",
    ".txz",
    ".tbz",
    ".tar",
    ".zip",
    ".7z",
    ".gz",
    ".xz",
    ".bz2",
    ".zst",
    ".whl",
    ".exe",
    ".msi",
    ".msix",
    ".appimage",
    ".dmg",
    ".pkg",
    ".deb",
    ".rpm",
    ".apk",
    ".snap",
    ".flatpak",
    ".jar",
    ".pyz",
    ".sh",
    ".ps1",
    ".json",
    ".txt",
}
INSTALLABLE_KINDS = {
    OS_LINUX: (".appimage", ".tar", ".tar.gz", ".tgz", ".zip", ".whl"),
    OS_WINDOWS: (".zip", ".exe", ".msi", ".whl"),
    OS_MACOS: (".tar", ".tar.gz", ".tgz", ".zip", ".whl"),
}
UNSUPPORTED_ARCHIVE_EXTENSIONS = {
    ".tar.xz",
    ".tar.bz2",
    ".tar.zst",
    ".txz",
    ".tbz",
    ".7z",
    ".gz",
    ".xz",
    ".bz2",
    ".zst",
}
_IMPLIED_OS_BY_EXTENSION = {
    ".appimage": OS_LINUX,
    ".deb": OS_LINUX,
    ".rpm": OS_LINUX,
    ".snap": OS_LINUX,
    ".flatpak": OS_LINUX,
    ".exe": OS_WINDOWS,
    ".msi": OS_WINDOWS,
    ".msix": OS_WINDOWS,
    ".dmg": OS_MACOS,
    ".pkg": OS_MACOS,
}
SIDECAR_SUFFIXES = (
    ".sha256",
    ".sha256sum",
    ".sha512",
    ".sha512sum",
    ".sha1",
    ".md5",
    ".sum",
    ".sig",
    ".asc",
    ".minisig",
    ".pem",
    ".crt",
    ".cert",
    ".sbom",
    ".spdx",
    ".spdx.json",
    ".cdx.json",
    ".bom.json",
    ".intoto.jsonl",
    ".sigstore",
    ".sigstore.json",
    ".zsync",
)
_SIDECAR_NAMES = {"checksums", "sha256sums", "sha512sums", "md5sums"}
EXTENSION_CONTENT_TYPES = {
    ".tar": {"application/x-tar"},
    ".tar.gz": {"application/gzip", "application/x-gzip", "application/x-gtar"},
    ".tgz": {"application/gzip", "application/x-gzip", "application/x-gtar"},
    ".zip": {"application/zip", "application/x-zip-compressed"},
    ".whl": {"application/x-wheel+zip", "application/vnd.python-wheel"},
}
SELECTION_HINT = "Narrow the selection with --asset-name, --os, --arch, --ext, or a target selector."
EXECUTABLE_KIND = "executable"
"""Asset kind of bare executables: native programs published as one file without an extension.

It is written without a dot (``--ext executable``, ``preferred_extensions: [executable]``) and
exists on Linux and macOS only. See :func:`is_bare_name`.
"""
BARE_EXECUTABLE_OSES = (OS_LINUX, OS_MACOS)
"""Target operating systems on which release assets may be bare executables."""
BARE_TIE_REASON = "bare executable; another kind fits at the same priority"
BARE_NO_OS_REASON = "bare file whose name identifies no OS; select it with a pattern"
BARE_OFF_OS_REASON = "bare executables do not run on {os}"
BARE_WINDOWS_HINT = (
    "Bare executables do not run on Windows: standalone .exe files are selected by default, or with --ext .exe."
)
WINDOWS_INSTALLER_KINDS = (".exe", ".msi")
"""Asset kinds that may be Windows installers; :func:`is_windows_installer_name` decides by name."""
INSTALLER_NAME_MARKERS = ("setup", "installer", "install")
"""Words that make an ``.exe`` a Windows installer when its name (without the extension) contains one."""
WINDOWS_INSTALLER_REASON = (
    "Windows installer: gitnest hands it off; request it with --ext .exe/.msi or a pattern such as '*Setup*.exe'"
)
WINDOWS_INSTALLER_HINT = (
    "Windows installers are selected only on request: pass --ext .msi or --ext .exe, "
    "or a pattern such as '*Setup*.exe'."
)

_WHEEL_LINUX_PLATFORM = re.compile(r"^(?P<family>manylinux|musllinux|linux)(?:\d+|_\d+_\d+)?_(?P<arch>.+)$")
_WHEEL_MACOS_PLATFORM = re.compile(r"^macosx_\d+_\d+_(?P<arch>.+)$")
_WHEEL_MACOS_UNIVERSAL = {"universal", "universal2"}
_WHEEL_MACOS_X86_64 = {"intel", "fat64", "fat3"}
_WHEEL_WINDOWS_PLATFORMS = {"win32": ARCH_X86, "win_amd64": ARCH_X86_64, "win_arm64": ARCH_ARM64}


class _AssetLike(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def content_type(self) -> str | None: ...


A = TypeVar("A", bound=_AssetLike)


@dataclass(frozen=True)
class Platform:
    """Target platform for asset selection.

    :param os: one of :data:`OS_VALUES`.
    :param arch: one of :data:`ARCH_VALUES`.
    :param libc: ``gnu`` or ``musl`` for Linux targets, otherwise ``None``.
    """

    os: str
    arch: str
    libc: str | None = None

    def __str__(self) -> str:
        suffix = f" ({self.libc})" if self.libc else ""
        return f"{self.os}/{self.arch}{suffix}"


CHANNEL_STABLE = "stable"
"""Release channel of installs that follow the newest stable release."""
CHANNEL_PRERELEASE = "prerelease"
"""Release channel of installs that follow pre-releases too (``--pre``)."""


@dataclass(frozen=True)
class SelectionInputs:
    """Inputs used to choose a downloaded asset, as stored in install records.

    ``os``, ``arch``, and ``libc`` are the resolved target platform, ``ext``,
    ``filters``, and ``pattern`` (a release target's asset-name pattern) are the
    user's narrowing options, ``source_url`` is the URL or target the user
    installed from, and ``channel`` is :data:`CHANNEL_STABLE` or
    :data:`CHANNEL_PRERELEASE` (``None`` in records written before channels, read as stable).
    """

    os: str | None = None
    arch: str | None = None
    libc: str | None = None
    ext: str | None = None
    filters: tuple[str, ...] = ()
    source_url: str | None = None
    pattern: str | None = None
    channel: str | None = None

    def as_record(self) -> dict[str, Any]:
        """Return a YAML-safe mapping for install metadata."""
        return {
            "os": self.os,
            "arch": self.arch,
            "libc": self.libc,
            "ext": self.ext,
            "filters": list(self.filters),
            "pattern": self.pattern,
            "source_url": self.source_url,
            "channel": self.channel,
        }

    @classmethod
    def from_record(cls, data: Any) -> SelectionInputs | None:
        """Load inputs written by :meth:`as_record`; return ``None`` for missing data."""
        if not isinstance(data, dict):
            return None
        filters = data.get("filters") or ()
        if not isinstance(filters, list | tuple):
            filters = ()

        def text(key: str) -> str | None:
            value = data.get(key)
            return str(value) if value is not None else None

        return cls(
            os=text("os"),
            arch=text("arch"),
            libc=text("libc"),
            ext=text("ext"),
            filters=tuple(str(item) for item in filters),
            source_url=text("source_url"),
            pattern=text("pattern"),
            channel=text("channel"),
        )


@dataclass(frozen=True)
class AssetPreferences:
    """Configured asset preferences for one target OS.

    ``extensions`` are asset kinds tried in order as if each were ``--ext``;
    ``variants`` are name words that only break ties. Values are normalized:
    extensions to lowercase dot-prefixed form, variants to lowercase.
    """

    extensions: tuple[str, ...] = ()
    variants: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "extensions", tuple(normalize_ext(item) for item in self.extensions))
        object.__setattr__(self, "variants", tuple(item.strip().lower() for item in self.variants))
        if any(not item for item in self.variants):
            raise ValueError("Preferred variants cannot be empty")


@dataclass(frozen=True)
class AssetDecision:
    """Whether one release asset survived selection, and why not if excluded."""

    name: str
    kept: bool
    reason: str | None = None


@dataclass(frozen=True)
class SelectionResult(Generic[A]):
    """Outcome of :func:`select_assets`.

    ``candidates`` keeps release order. ``decisions`` covers every input asset.
    ``kind_matched`` is false when no asset had the requested or an installable kind.
    ``preference`` and ``variant`` name the configured entries that decided the
    selection; ``ignored_preferences`` lists extension entries not selectable on
    the target OS; ``preference_notes`` explains skipped system package entries.
    ``pattern`` is the asset-name pattern applied, if any; ``ext`` includes the
    kind taken from it.
    """

    platform: Platform
    ext: str | None
    filters: tuple[str, ...]
    candidates: tuple[A, ...]
    decisions: tuple[AssetDecision, ...]
    kind_matched: bool
    preference: str | None = None
    variant: str | None = None
    ignored_preferences: tuple[str, ...] = ()
    preference_notes: tuple[str, ...] = ()
    pattern: str | None = None

    @property
    def selected(self) -> A | None:
        """Return the single remaining candidate, or ``None`` on a tie or no match."""
        return self.candidates[0] if len(self.candidates) == 1 else None


class AssetSelectionError(ValueError):
    """Raised when selection ends without exactly one asset and no choice is possible."""


@dataclass(frozen=True)
class _Traits:
    oses: frozenset[str]
    arches: frozenset[str]
    libcs: frozenset[str]
    universal: bool
    wheel_tags: frozenset[Tag] | None = None


def _accepted(values: Iterable[str]) -> str:
    return ", ".join(values)


def normalize_os(value: str) -> str:
    """Return the canonical OS name for a user value such as ``darwin`` or ``win``."""
    normalized = OS_ALIASES.get(value.strip().lower())
    if normalized is None:
        raise ValueError(f"Unknown operating system: {value}. Accepted values: {_accepted(OS_ALIASES)}")
    return normalized


def normalize_arch(value: str) -> str:
    """Return the canonical architecture for a user value such as ``amd64`` or ``aarch64``."""
    normalized = ARCH_ALIASES.get(value.strip().lower())
    if normalized is None:
        raise ValueError(f"Unknown architecture: {value}. Accepted values: {_accepted(ARCH_ALIASES)}")
    return normalized


def normalize_libc(value: str) -> str:
    """Return ``gnu`` or ``musl`` for a libc value."""
    normalized = LIBC_ALIASES.get(value.strip().lower())
    if normalized is None:
        raise ValueError(f"Unknown libc: {value}. Accepted values: {_accepted(LIBC_ALIASES)}")
    return normalized


# Host probes are module functions so tests can monkeypatch them; nothing is probed at import time.
def _system() -> str:
    return _platform.system()


def _machine() -> str:
    return _platform.machine()


def _macos_translated() -> bool:
    try:
        result = subprocess.run(
            ["sysctl", "-n", "sysctl.proc_translated"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.stdout.strip() == "1"


def _windows_native_machine() -> str | None:
    try:
        import ctypes
        from ctypes import wintypes

        kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
        process_machine = wintypes.USHORT()
        native_machine = wintypes.USHORT()
        if kernel32.IsWow64Process2(
            kernel32.GetCurrentProcess(),
            ctypes.byref(process_machine),
            ctypes.byref(native_machine),
        ):
            machine = {0xAA64: "ARM64", 0x8664: "AMD64", 0x014C: "x86"}.get(native_machine.value)
            if machine is not None:
                return machine
    except (AttributeError, ImportError, OSError):
        pass
    return os.environ.get("PROCESSOR_ARCHITEW6432") or None


def _linux_libc() -> str:
    name, _version = _platform.libc_ver()
    if name == "glibc":
        return LIBC_GNU
    if any(Path("/lib").glob("ld-musl-*")):
        return LIBC_MUSL
    return LIBC_GNU


FAMILY_DEBIAN = "debian"
FAMILY_FEDORA = "fedora"
FAMILY_SUSE = "suse"
SYSTEM_PACKAGE_KINDS = (".deb", ".rpm")
_FAMILY_IDS = {
    "debian": FAMILY_DEBIAN,
    "ubuntu": FAMILY_DEBIAN,
    "fedora": FAMILY_FEDORA,
    "rhel": FAMILY_FEDORA,
    "centos": FAMILY_FEDORA,
    "suse": FAMILY_SUSE,
    "opensuse": FAMILY_SUSE,
    "sles": FAMILY_SUSE,
}
_FAMILY_TOOLS = {
    FAMILY_DEBIAN: ("dpkg-deb", "dpkg-query", "apt"),
    FAMILY_FEDORA: ("rpm", "dnf"),
    FAMILY_SUSE: ("rpm", "zypper"),
}
FAMILY_PACKAGE_KIND = {FAMILY_DEBIAN: ".deb", FAMILY_FEDORA: ".rpm", FAMILY_SUSE: ".rpm"}
PACKAGE_KIND_REQUIREMENT = {
    ".deb": "a Debian-family system (apt)",
    ".rpm": "a Fedora/RHEL-family (dnf) or SUSE-family (zypper) system",
}


def _os_release() -> dict[str, str]:
    for candidate in (Path("/etc/os-release"), Path("/usr/lib/os-release")):
        try:
            text = candidate.read_text()
        except OSError:
            continue
        values: dict[str, str] = {}
        for line in text.splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() and not key.lstrip().startswith("#"):
                values[key.strip()] = value.strip().strip("'\"")
        return values
    return {}


def _which(name: str) -> str | None:
    return shutil.which(name)


def detect_linux_family() -> str | None:
    """Return ``debian``, ``fedora``, or ``suse`` for this Linux machine, or ``None``.

    The family comes from ``ID`` and ``ID_LIKE`` in the OS release file and
    counts only when its package tools are on ``PATH`` (``dpkg-deb``,
    ``dpkg-query``, and ``apt``; or ``rpm`` with ``dnf`` or ``zypper``).
    """
    release = _os_release()
    tokens = [release.get("ID", ""), *release.get("ID_LIKE", "").split()]
    for token in tokens:
        family = _FAMILY_IDS.get(token.lower())
        if family is None:
            continue
        if all(_which(tool) for tool in _FAMILY_TOOLS[family]):
            return family
        return None
    return None


def host_package_kinds() -> frozenset[str]:
    """Return the system package kinds (``.deb``/``.rpm``) this machine can hand off."""
    if _system().lower() != "linux":
        return frozenset()
    family = detect_linux_family()
    return frozenset({FAMILY_PACKAGE_KIND[family]}) if family else frozenset()


def package_kind_requirement(kind: str) -> str:
    """Explain which systems support a ``.deb`` or ``.rpm`` package kind."""
    return f"{kind} packages need {PACKAGE_KIND_REQUIREMENT[kind]}"


def _host_os() -> str:
    system = _system()
    try:
        return normalize_os(system)
    except ValueError as exc:
        raise ValueError(f"Unsupported host operating system: {system}. Use --os with one of: {_accepted(OS_VALUES)}") from exc


def _host_arch(os_name: str) -> str:
    machine = _machine()
    if os_name == OS_WINDOWS:
        machine = _windows_native_machine() or machine
    try:
        arch = normalize_arch(machine)
    except ValueError as exc:
        raise ValueError(
            f"Unsupported host architecture: {machine}. Use --arch with one of: {_accepted(ARCH_VALUES)}"
        ) from exc
    if os_name == OS_MACOS and arch == ARCH_X86_64 and _macos_translated():
        return ARCH_ARM64
    return arch


def detect_platform() -> Platform:
    """Detect the native OS, CPU architecture, and Linux libc of this machine.

    The native architecture is reported even when Python runs under translation
    (Rosetta on Apple silicon, x64 emulation on Windows ARM64).
    """
    os_name = _host_os()
    return Platform(
        os=os_name,
        arch=_host_arch(os_name),
        libc=_linux_libc() if os_name == OS_LINUX else None,
    )


def resolve_platform(os_name: str | None = None, arch: str | None = None, libc: str | None = None) -> Platform:
    """Return the target platform, filling missing values from the host.

    :param os_name: OS override, any value accepted by :func:`normalize_os`.
    :param arch: architecture override, any value accepted by :func:`normalize_arch`.
    :param libc: libc override for Linux targets; defaults to the host libc on Linux hosts, else ``gnu``.
    """
    host: Platform | None = None

    def get_host() -> Platform:
        nonlocal host
        if host is None:
            host = detect_platform()
        return host

    target_os = normalize_os(os_name) if os_name else get_host().os
    target_arch = normalize_arch(arch) if arch else get_host().arch
    target_libc: str | None = None
    if target_os == OS_LINUX:
        if libc:
            target_libc = normalize_libc(libc)
        elif os_name is None or get_host().os == OS_LINUX:
            target_libc = get_host().libc or LIBC_GNU
        else:
            target_libc = LIBC_GNU
    return Platform(os=target_os, arch=target_arch, libc=target_libc)


def host_os() -> str | None:
    """Return this machine's OS as one of :data:`OS_VALUES`, or ``None`` when it is none of them."""
    try:
        return _host_os()
    except ValueError:
        return None


def runs_arch(target: Platform, arch: str) -> bool:
    """Return whether ``target`` runs programs built for ``arch``, natively or through a fallback.

    The fallbacks are those of selection: x86_64 under Rosetta on Apple silicon, x86_64 and
    32-bit x86 emulation on Windows ARM64, and 32-bit x86 on x86_64 Linux and Windows.
    """
    return any(tier is not None and arch in tier for _label, tier in _arch_tiers(target))


def is_host_platform(target: Platform) -> bool:
    """Return whether ``target`` is the machine gitnest runs on (OS and architecture)."""
    try:
        host = detect_platform()
    except ValueError:
        return False
    return host.os == target.os and host.arch == target.arch


def _interpreter_tags() -> frozenset[Tag]:
    return frozenset(sys_tags())


def asset_extension(name: str) -> str | None:
    """Return the lowercase recognized extension of an asset name, or ``None``."""
    lower = name.lower()
    for ext in COMPOUND_ASSET_EXTENSIONS:
        if lower.endswith(ext):
            return ext
    suffix = Path(lower).suffix
    return suffix if suffix in KNOWN_ASSET_EXTENSIONS else None


def normalize_pattern(pattern: str | None) -> str | None:
    """Return ``pattern``, or ``None`` when it is empty or ``*`` and so selects nothing."""
    if pattern is None or pattern.strip() in {"", "*"}:
        return None
    return pattern


def pattern_extension(pattern: str) -> str | None:
    """Return the asset kind fixed by a pattern's literal ending, such as ``.tar.gz`` for ``*musl*.tar.gz``."""
    last_special = max(pattern.rfind(char) for char in "*?[]")
    tail = pattern[last_special + 1 :]
    return asset_extension(f"x{tail}") if tail else None


def matches_pattern(name: str, pattern: str) -> bool:
    """Return whether the whole asset ``name`` matches ``pattern``, ignoring case on every OS."""
    return fnmatchcase(name.lower(), pattern.lower())


def is_windows_installer_name(name: str) -> bool:
    """Return whether the file ``name`` is a Windows installer, judged by its name alone on every OS.

    An ``.msi`` file is an installer; an ``.exe`` file is one when its name without the extension
    contains ``setup``, ``installer``, or ``install``, ignoring case. Other ``.exe`` files are
    standalone executables. gitnest never runs installers: it hands them off.
    """
    lower = name.lower()
    if lower.endswith(".msi"):
        return True
    if not lower.endswith(".exe"):
        return False
    stem = lower[: -len(".exe")]
    return any(marker in stem for marker in INSTALLER_NAME_MARKERS)


def is_bare_name(name: str) -> bool:
    """Return whether the file ``name`` has no extension, as bare executables are published.

    A name is bare when it has no extension gitnest knows and either contains no dot or ends
    in a version part: the text after its last dot is all digits or contains ``-`` or ``_``
    (``tool-1.2.3-linux-amd64``). Any other last dot part, known or not (``.so``, ``.vsix``),
    is an extension, so the name is not bare.
    """
    if asset_extension(name) is not None:
        return False
    _stem, dot, tail = name.rpartition(".")
    if not dot:
        return True
    return tail.isdigit() or "-" in tail or "_" in tail


def is_sidecar(name: str) -> bool:
    """Return whether an asset is a checksum, signature, certificate, SBOM, or attestation file."""
    lower = name.lower()
    if lower.endswith(SIDECAR_SUFFIXES):
        return True
    stem = lower.split(".", maxsplit=1)[0]
    return stem in _SIDECAR_NAMES


def tokenize(name: str) -> tuple[str, ...]:
    """Split an asset name into lowercase tokens, keeping ``x86_64``/``x86-64`` together."""
    lower = name.lower()
    ext = asset_extension(lower)
    if ext is not None:
        lower = lower[: -len(ext)]
    lower = _X86_64_PATTERN.sub(_X86_64_PLACEHOLDER, lower)
    return tuple(token for token in _TOKEN_SPLIT.split(lower) if token)


def _name_traits(name: str) -> _Traits:
    oses: set[str] = set()
    arches: set[str] = set()
    implied_arches: set[str] = set()
    libcs: set[str] = set()
    universal = False
    for token in tokenize(name):
        if token in _NAME_OS_TOKENS:
            oses.add(_NAME_OS_TOKENS[token])
        elif _VERSIONED_MACOS_TOKEN.fullmatch(token):
            oses.add(OS_MACOS)
        if token in _NAME_IMPLIED_ARCH:
            implied_arches.add(_NAME_IMPLIED_ARCH[token])
        if token in _NAME_ARCH_TOKENS:
            arches.add(_NAME_ARCH_TOKENS[token])
        if token in _NAME_LIBC_TOKENS:
            libcs.add(_NAME_LIBC_TOKENS[token])
        if token in _UNIVERSAL_TOKENS:
            universal = True
    ext = asset_extension(name)
    if not oses and ext in _IMPLIED_OS_BY_EXTENSION:
        oses.add(_IMPLIED_OS_BY_EXTENSION[ext])
    return _Traits(
        oses=frozenset(oses),
        arches=frozenset(arches or implied_arches),
        libcs=frozenset(libcs),
        universal=universal,
    )


def _wheel_arch(value: str) -> str:
    return ARCH_ALIASES.get(value, value)


def _wheel_traits(name: str) -> _Traits | None:
    try:
        _name, _version, _build, tags = parse_wheel_filename(name)
    except InvalidWheelFilename:
        return None
    oses: set[str] = set()
    arches: set[str] = set()
    libcs: set[str] = set()
    universal = False
    for tag in tags:
        platform_tag = tag.platform
        if platform_tag == "any":
            continue
        linux = _WHEEL_LINUX_PLATFORM.match(platform_tag)
        macos = _WHEEL_MACOS_PLATFORM.match(platform_tag)
        if linux is not None:
            oses.add(OS_LINUX)
            arches.add(_wheel_arch(linux.group("arch")))
            family = linux.group("family")
            if family == "manylinux":
                libcs.add(LIBC_GNU)
            elif family == "musllinux":
                libcs.add(LIBC_MUSL)
        elif macos is not None:
            oses.add(OS_MACOS)
            arch = macos.group("arch")
            if arch in _WHEEL_MACOS_UNIVERSAL:
                universal = True
            elif arch in _WHEEL_MACOS_X86_64:
                arches.add(ARCH_X86_64)
            else:
                arches.add(_wheel_arch(arch))
        elif platform_tag in _WHEEL_WINDOWS_PLATFORMS:
            oses.add(OS_WINDOWS)
            arches.add(_WHEEL_WINDOWS_PLATFORMS[platform_tag])
        else:
            oses.add(platform_tag)
    return _Traits(
        oses=frozenset(oses),
        arches=frozenset(arches),
        libcs=frozenset(libcs),
        universal=universal,
        wheel_tags=frozenset(tags),
    )


def _asset_traits(name: str) -> _Traits:
    if name.lower().endswith(".whl"):
        traits = _wheel_traits(name)
        if traits is not None:
            return traits
    return _name_traits(name)


def normalize_ext(ext: str) -> str:
    """Return a lowercase, dot-prefixed extension, or :data:`EXECUTABLE_KIND` (any case) as is."""
    value = ext.strip().lower()
    if not value or value == ".":
        raise ValueError("Extension cannot be empty")
    if value == EXECUTABLE_KIND:
        return value
    return value if value.startswith(".") else f".{value}"


def _matches_ext(asset: _AssetLike, ext: str) -> bool:
    if asset.name.lower().endswith(ext):
        return True
    content_type = (asset.content_type or "").lower()
    return bool(content_type) and content_type in EXTENSION_CONTENT_TYPES.get(ext, set())


def _not_kind_reason(ext: str) -> str:
    return "not a bare executable" if ext == EXECUTABLE_KIND else f"not a {ext} asset"


def _kind_reason(name: str, target_os: str, traits: _Traits) -> str:
    kind = asset_extension(name)
    if kind in UNSUPPORTED_ARCHIVE_EXTENSIONS:
        return f"format {kind} is not supported for installation"
    if kind is None:
        if target_os in BARE_EXECUTABLE_OSES and is_bare_name(name) and not traits.oses:
            return BARE_NO_OS_REASON
        return "no installable file extension"
    return f"format {kind} is not installable on {target_os}"


def _arch_tiers(target: Platform) -> list[tuple[str, frozenset[str] | None]]:
    """Return architecture preference tiers; ``None`` marks the universal tier."""
    tiers: list[tuple[str, frozenset[str] | None]] = [("native", frozenset({target.arch}))]
    if target.os == OS_MACOS:
        tiers.append(("universal", None))
    tiers.append(("architecture-neutral", frozenset()))
    if target.os == OS_MACOS and target.arch == ARCH_ARM64:
        tiers.append(("x86_64 (Rosetta)", frozenset({ARCH_X86_64})))
    if target.os == OS_WINDOWS and target.arch == ARCH_ARM64:
        tiers.append(("x86_64 (emulated)", frozenset({ARCH_X86_64})))
        tiers.append(("32-bit x86 (emulated)", frozenset({ARCH_X86})))
    if target.arch == ARCH_X86_64 and target.os in {OS_LINUX, OS_WINDOWS}:
        tiers.append(("32-bit x86", frozenset({ARCH_X86})))
    return tiers


def _in_arch_tier(traits: _Traits, tier: frozenset[str] | None) -> bool:
    if tier is None:
        return traits.universal
    if not tier:
        return not traits.arches and not traits.universal
    return bool(traits.arches & tier)


def _libc_tiers(libc: str) -> list[tuple[str, frozenset[str]]]:
    tiers = [(libc, frozenset({libc})), ("libc-neutral", frozenset())]
    if libc == LIBC_GNU:
        tiers.append((LIBC_MUSL, frozenset({LIBC_MUSL})))
    return tiers


def _in_libc_tier(traits: _Traits, tier: frozenset[str]) -> bool:
    if not tier:
        return not traits.libcs
    return bool(traits.libcs & tier)


def platform_mismatch(name: str, target: Platform) -> str | None:
    """Return why the file ``name`` cannot run on ``target``, or ``None`` when it can.

    Judges one file alone with the OS, architecture, and libc rules of
    :func:`select_assets`: a name without OS, architecture, or libc tokens (a
    source archive, a pure-Python wheel) fits any target, and the fallbacks
    selection accepts (32-bit x86 on x86_64, musl on glibc, Rosetta, Windows ARM64
    emulation) fit too. Wheel interpreter tags are not checked: the target Python
    may not be the one running gitnest.
    """
    traits = _asset_traits(name)
    if traits.oses and target.os not in traits.oses:
        return f"built for {', '.join(sorted(traits.oses))}"
    if not any(_in_arch_tier(traits, tier) for _label, tier in _arch_tiers(target)):
        return f"built for {', '.join(sorted(traits.arches)) or 'universal (macOS) binaries'}"
    if target.os == OS_LINUX and target.libc and not any(
        _in_libc_tier(traits, tier) for _label, tier in _libc_tiers(target.libc)
    ):
        return f"built for {', '.join(sorted(traits.libcs))} libc"
    return None


def _constant_reason(text: str) -> Callable[[int], str]:
    return lambda _index: text


def _wheel_compatible(traits: _Traits, interpreter_tags: frozenset[Tag]) -> bool:
    if traits.wheel_tags is None:
        return True
    return bool(traits.wheel_tags & interpreter_tags)


def _validate_filters(filters: Sequence[str]) -> tuple[str, ...]:
    result: list[str] = []
    for item in filters:
        value = item.strip()
        if not value or value == "^":
            raise ValueError("--asset-name filters cannot be empty")
        result.append(value)
    return tuple(result)


def select_assets(
    assets: Sequence[A],
    target: Platform,
    *,
    ext: str | None = None,
    filters: Sequence[str] = (),
    check_interpreter: bool = False,
    preferences: AssetPreferences | None = None,
    package_kinds: frozenset[str] | None = None,
    check_explicit_packages: bool = False,
    pattern: str | None = None,
) -> SelectionResult[A]:
    """Choose the release assets that fit ``target``.

    Stages, in order: drop sidecar files; keep names matching ``pattern``
    (whole name, case-insensitive ``*``/``?``/``[...]``); keep the ``ext`` kind
    (or kinds gitnest can install on the target OS); apply ``filters`` (``^`` prefix
    excludes); keep the target OS, then the best architecture tier, then the best
    Linux libc tier. Assets naming no OS are used only when no OS-specific asset
    fits. Wheels are judged by their compatibility tags, and by the running
    interpreter's tags when ``check_interpreter`` is true.

    Without ``ext``, a ``pattern`` whose literal ending is a known extension (for
    example ``*musl*.tar.gz``) sets ``ext`` to it.

    Without ``ext``, ``preferences.extensions`` are tried in order as if each were
    ``ext``; the first entry leaving a candidate decides the kind, entries not
    selectable on the target OS are reported as ignored, and when none fits the
    stages run without ``ext``. ``preferences.variants`` then narrow remaining
    ties to names containing the word as a whole token.

    System package kinds (``.deb``/``.rpm``) are never chosen implicitly; only an
    explicit ``ext`` or a preference entry selects them, on Linux targets. When
    ``package_kinds`` is given, preference entries outside it are skipped with a
    note, and with ``check_explicit_packages`` an explicit ``ext`` outside it
    matches nothing.

    Windows installers (see :func:`is_windows_installer_name`) are likewise never chosen
    implicitly on Windows targets: only an ``ext`` of ``.exe`` or ``.msi`` (including one
    taken from ``pattern``), a ``pattern`` that matches them, or a preference entry selects
    them. ``filters`` alone do not. Excluded installers carry
    :data:`WINDOWS_INSTALLER_REASON`.

    Bare executables (:data:`EXECUTABLE_KIND`, see :func:`is_bare_name`) are a kind on
    Linux and macOS targets only. Without ``ext`` they are candidates when their name
    identifies an OS (any name a ``pattern`` matches qualifies), rank by OS, architecture,
    and libc like other kinds, and are dropped with :data:`BARE_TIE_REASON` when an asset of
    another kind remains after the libc step. ``ext="executable"`` or a preference entry
    keeps only bare executables whose name identifies an OS (or that ``pattern`` matched).

    :returns: a :class:`SelectionResult`; a single candidate is the selection.
    """
    asset_pattern = normalize_pattern(pattern)
    if not ext and asset_pattern is not None:
        ext = pattern_extension(asset_pattern)
    normalized_ext = normalize_ext(ext) if ext else None
    asset_filters = _validate_filters(filters)
    traits = [_asset_traits(asset.name) for asset in assets]

    def run(run_ext: str | None, blocked: str | None = None) -> tuple[list[int], dict[int, str], bool]:
        return _run_pipeline(
            assets, traits, target, run_ext, asset_filters, check_interpreter, blocked, asset_pattern
        )

    explicit_block: str | None = None
    if (
        check_explicit_packages
        and normalized_ext in SYSTEM_PACKAGE_KINDS
        and (package_kinds is None or normalized_ext not in package_kinds)
    ):
        explicit_block = package_kind_requirement(normalized_ext)

    preference: str | None = None
    ignored: tuple[str, ...] = ()
    notes: list[str] = []
    outcome: tuple[list[int], dict[int, str], bool] | None = None
    if normalized_ext is None and preferences is not None and preferences.extensions:
        selectable = INSTALLABLE_KINDS.get(target.os, ())
        if target.os == OS_LINUX:
            selectable = (*selectable, *SYSTEM_PACKAGE_KINDS)
        if target.os in BARE_EXECUTABLE_OSES:
            selectable = (*selectable, EXECUTABLE_KIND)
        ignored = tuple(entry for entry in preferences.extensions if entry not in selectable)
        for entry in preferences.extensions:
            if entry in ignored:
                continue
            if entry in SYSTEM_PACKAGE_KINDS and package_kinds is not None and entry not in package_kinds:
                notes.append(f"{entry} skipped: {package_kind_requirement(entry)}")
                continue
            pool, reasons, kind_matched = run(entry)
            if pool:
                for index, reason in reasons.items():
                    if reason == _not_kind_reason(entry):
                        reasons[index] = f"not the preferred {entry} kind"
                preference = entry
                outcome = (pool, reasons, kind_matched)
                break
    pool, reasons, kind_matched = outcome or run(normalized_ext, explicit_block)

    variant: str | None = None
    if preferences is not None and len(pool) > 1:
        for word in preferences.variants:
            narrowed = [i for i in pool if word in tokenize(assets[i].name)]
            if narrowed and len(narrowed) < len(pool):
                for index in pool:
                    if index not in narrowed:
                        reasons[index] = f"not the preferred {word} variant"
                pool = narrowed
                variant = word
            if len(pool) == 1:
                break

    candidates = tuple(assets[i] for i in pool)
    decisions = tuple(
        AssetDecision(name=asset.name, kept=index in pool, reason=reasons.get(index))
        for index, asset in enumerate(assets)
    )
    return SelectionResult(
        platform=target,
        ext=normalized_ext,
        filters=asset_filters,
        candidates=candidates,
        decisions=decisions,
        kind_matched=kind_matched,
        preference=preference,
        variant=variant,
        ignored_preferences=ignored,
        preference_notes=tuple(notes),
        pattern=asset_pattern,
    )


def _run_pipeline(
    assets: Sequence[_AssetLike],
    traits: Sequence[_Traits],
    target: Platform,
    normalized_ext: str | None,
    asset_filters: tuple[str, ...],
    check_interpreter: bool,
    blocked_kind_reason: str | None = None,
    pattern: str | None = None,
) -> tuple[list[int], dict[int, str], bool]:
    reasons: dict[int, str] = {}
    pool = list(range(len(assets)))

    def keep(indices: list[int], reason: Callable[[int], str]) -> list[int]:
        kept = set(indices)
        for index in pool:
            if index not in kept:
                reasons[index] = reason(index)
        return indices

    pool = keep([i for i in pool if not is_sidecar(assets[i].name)], lambda i: "checksum or signature file")
    if pattern is not None:
        pool = keep(
            [i for i in pool if matches_pattern(assets[i].name, pattern)],
            _constant_reason(f"does not match pattern {pattern}"),
        )

    bare_allowed = target.os in BARE_EXECUTABLE_OSES

    def is_bare(i: int) -> bool:
        # A pattern names its assets explicitly, so they need not name an OS.
        return bare_allowed and is_bare_name(assets[i].name) and (pattern is not None or bool(traits[i].oses))

    if normalized_ext == EXECUTABLE_KIND:

        def bare_reason(i: int) -> str:
            if not is_bare_name(assets[i].name):
                return _not_kind_reason(EXECUTABLE_KIND)
            return BARE_NO_OS_REASON if bare_allowed else BARE_OFF_OS_REASON.format(os=target.os)

        pool = keep([i for i in pool if is_bare(i)], bare_reason)
    elif normalized_ext is not None:
        matching = [i for i in pool if _matches_ext(assets[i], normalized_ext)]
        if blocked_kind_reason is not None and matching:
            blocked = set(matching)
            keep([], lambda i: blocked_kind_reason if i in blocked else _not_kind_reason(normalized_ext))
            return [], reasons, True
        pool = keep(matching, lambda i: _not_kind_reason(normalized_ext))
    else:
        installable = INSTALLABLE_KINDS.get(target.os, ())
        pool = keep(
            [i for i in pool if asset_extension(assets[i].name) in installable or is_bare(i)],
            lambda i: _kind_reason(assets[i].name, target.os, traits[i]),
        )
        if target.os == OS_WINDOWS and pattern is None:
            # Installers are handed off, never run: only an explicit kind or a pattern requests them.
            pool = keep(
                [i for i in pool if not is_windows_installer_name(assets[i].name)],
                _constant_reason(WINDOWS_INSTALLER_REASON),
            )
    kind_matched = bool(pool)

    for asset_filter in asset_filters:
        if asset_filter.startswith("^"):
            needle = asset_filter[1:].lower()
            pool = keep(
                [i for i in pool if needle not in assets[i].name.lower()],
                _constant_reason(f"excluded by --asset-name {asset_filter}"),
            )
        else:
            needle = asset_filter.lower()
            pool = keep(
                [i for i in pool if needle in assets[i].name.lower()],
                _constant_reason(f"does not contain --asset-name {asset_filter}"),
            )

    if check_interpreter:
        interpreter_tags = _interpreter_tags()
        pool = keep(
            [i for i in pool if _wheel_compatible(traits[i], interpreter_tags)],
            _constant_reason("wheel tags are incompatible with this Python"),
        )

    exact_os = [i for i in pool if target.os in traits[i].oses]
    neutral_os = [i for i in pool if not traits[i].oses]
    if exact_os:
        pool = keep(
            exact_os,
            lambda i: "names no operating system while OS-specific assets fit"
            if not traits[i].oses
            else f"built for {', '.join(sorted(traits[i].oses))}",
        )
    else:
        pool = keep(neutral_os, lambda i: f"built for {', '.join(sorted(traits[i].oses))}")

    if pool:
        tiers = _arch_tiers(target)
        for label, tier in tiers:
            tier_pool = [i for i in pool if _in_arch_tier(traits[i], tier)]
            if tier_pool:

                def arch_reason(i: int, label: str = label) -> str:
                    if any(_in_arch_tier(traits[i], other) for _name, other in tiers):
                        return f"lower architecture priority than {label} assets"
                    return f"built for {', '.join(sorted(traits[i].arches))}"

                pool = keep(tier_pool, arch_reason)
                break
        else:
            pool = keep([], lambda i: f"built for {', '.join(sorted(traits[i].arches))}")

    if pool and target.os == OS_LINUX and target.libc:
        libc_tiers = _libc_tiers(target.libc)
        for label, libc_tier in libc_tiers:
            tier_pool = [i for i in pool if _in_libc_tier(traits[i], libc_tier)]
            if tier_pool:

                def libc_reason(i: int, label: str = label) -> str:
                    if any(_in_libc_tier(traits[i], other) for _name, other in libc_tiers):
                        return f"lower libc priority than {label} assets"
                    return f"built for {', '.join(sorted(traits[i].libcs))} libc"

                pool = keep(tier_pool, libc_reason)
                break
        else:
            pool = keep([], lambda i: f"built for {', '.join(sorted(traits[i].libcs))} libc")

    if normalized_ext is None and bare_allowed:
        # Bare executables rank by platform fit like any kind, but lose ties to the other kinds.
        others = [i for i in pool if asset_extension(assets[i].name) is not None]
        if others and len(others) < len(pool):
            pool = keep(others, _constant_reason(BARE_TIE_REASON))

    return pool, reasons, kind_matched


def _decision_lines(result: SelectionResult[Any]) -> str:
    if not result.decisions:
        return "Release assets: none"
    lines = ["Release assets:"]
    for decision in result.decisions:
        status = "candidate" if decision.kept else decision.reason
        lines.append(f"  {decision.name}: {status}")
    return "\n".join(lines)


def no_match_message(result: SelectionResult[Any]) -> str:
    """Describe why no asset fits, listing every release asset and the selection hint."""
    if result.pattern is not None:
        headline = f"No release asset matching pattern {result.pattern} fits {result.platform}"
    elif result.ext == EXECUTABLE_KIND and not result.kind_matched:
        headline = "No release asset is a bare executable"
    elif result.ext is not None and not result.kind_matched:
        headline = f"No release asset matches extension: {result.ext}"
    else:
        headline = f"No release asset fits {result.platform}"
    parts = [headline, _decision_lines(result)]
    unsupported = sorted(
        {
            kind
            for decision in result.decisions
            if (kind := asset_extension(decision.name)) in UNSUPPORTED_ARCHIVE_EXTENSIONS
        }
    )
    if unsupported:
        parts.append(f"Formats gitnest cannot install yet: {', '.join(unsupported)}")
    if any(decision.reason == WINDOWS_INSTALLER_REASON for decision in result.decisions):
        parts.append(WINDOWS_INSTALLER_HINT)
    if result.ext == EXECUTABLE_KIND and result.platform.os not in BARE_EXECUTABLE_OSES:
        parts.append(BARE_WINDOWS_HINT)
    parts.append(SELECTION_HINT)
    return "\n".join(parts)


def ambiguity_message(result: SelectionResult[Any]) -> str:
    """Describe a tie, listing the remaining candidates and the selection hint."""
    names = "\n".join(f"  {asset.name}" for asset in result.candidates)
    return f"Multiple release assets match {result.platform}:\n{names}\n{SELECTION_HINT}"


def pick_asset(result: SelectionResult[A], *, choose: Callable[[Sequence[A]], A] | None = None) -> A:
    """Return the selected asset, asking ``choose`` to break ties.

    :raises AssetSelectionError: when nothing fits, or several fit and ``choose`` is ``None``.
    """
    if len(result.candidates) == 1:
        return result.candidates[0]
    if not result.candidates:
        raise AssetSelectionError(no_match_message(result))
    if choose is None:
        raise AssetSelectionError(ambiguity_message(result))
    chosen = choose(result.candidates)
    if chosen not in result.candidates:
        raise AssetSelectionError(f"Selected asset is not a candidate: {chosen.name}")
    return chosen
