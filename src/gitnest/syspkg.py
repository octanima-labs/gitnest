"""System package (``.deb``/``.rpm``) metadata, installed-state queries, and handoff commands.

gitnest never installs or removes system packages itself. It builds copy-paste
commands that pair the privileged package manager step with a gitnest
confirmation, and it reads package state through the distribution's own
read-only tools (``dpkg-deb``/``dpkg-query`` or ``rpm``).

Handoffs exist only on Linux, so commands are POSIX shell lines quoted with
:func:`shlex.quote` (Windows installer handoffs in :mod:`gitnest.installers` are PowerShell).
"""

from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .platforms import (
    FAMILY_DEBIAN,
    FAMILY_FEDORA,
    FAMILY_SUSE,
    SYSTEM_PACKAGE_KINDS,
    asset_extension,
    detect_linux_family,
    package_kind_requirement,
)

MANAGER_APT = "apt"
MANAGER_DNF = "dnf"
MANAGER_ZYPPER = "zypper"
FAMILY_MANAGERS = {FAMILY_DEBIAN: MANAGER_APT, FAMILY_FEDORA: MANAGER_DNF, FAMILY_SUSE: MANAGER_ZYPPER}
MANAGER_KINDS = {MANAGER_APT: ".deb", MANAGER_DNF: ".rpm", MANAGER_ZYPPER: ".rpm"}
_RPM_VERSION_FORMAT = "%{EPOCHNUM}:%{VERSION}-%{RELEASE}"
"""Includes the epoch so file and database versions compare as exact strings, as ``dpkg`` ``Version`` fields do."""


@dataclass(frozen=True)
class PackageInfo:
    """Name, version, and architecture read from a ``.deb`` or ``.rpm`` file."""

    name: str
    version: str
    arch: str
    kind: str


def _run(command: list[str]) -> tuple[int, str, str]:
    """Run a read-only package query; every subprocess of this module goes through here.

    :raises ValueError: when the tool cannot start (for example ``dpkg-deb`` is not installed).
    """
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise ValueError(f"Could not run {command[0]}: {exc}") from exc
    return result.returncode, result.stdout, result.stderr


def package_kind(path: str | Path) -> str | None:
    """Return ``.deb`` or ``.rpm`` for a system package file name, else ``None``."""
    kind = asset_extension(Path(path).name)
    return kind if kind in SYSTEM_PACKAGE_KINDS else None


def host_manager() -> str | None:
    """Return ``apt``, ``dnf``, or ``zypper`` for this machine, or ``None``."""
    family = detect_linux_family()
    return FAMILY_MANAGERS.get(family) if family else None


def manager_for(kind: str) -> str:
    """Return this machine's package manager for ``kind``.

    :raises ValueError: when this machine cannot hand off packages of ``kind``.
    """
    manager = host_manager()
    if manager is None or MANAGER_KINDS[manager] != kind:
        raise ValueError(package_kind_requirement(kind))
    return manager


def read_package(path: str | Path) -> PackageInfo:
    """Read the package name, version, and architecture from a ``.deb`` or ``.rpm`` file."""
    kind = package_kind(path)
    if kind is None:
        raise ValueError(f"Not a .deb or .rpm package: {path}")
    if kind == ".deb":
        rc, out, err = _run(["dpkg-deb", "-f", str(path), "Package", "Version", "Architecture"])
        fields = dict(line.split(": ", 1) for line in out.splitlines() if ": " in line)
        values = (fields.get("Package"), fields.get("Version"), fields.get("Architecture"))
    else:
        rc, out, err = _run(["rpm", "-qp", "--qf", f"%{{NAME}}\\n{_RPM_VERSION_FORMAT}\\n%{{ARCH}}\\n", str(path)])
        lines = out.splitlines()
        values = (lines[0], lines[1], lines[2]) if len(lines) >= 3 else (None, None, None)
    name, version, arch = values
    if rc != 0 or not name or not version:
        raise ValueError(f"Could not read package metadata from {path}: {err.strip() or out.strip()}")
    return PackageInfo(name=name.strip(), version=version.strip(), arch=(arch or "").strip(), kind=kind)


def installed_versions(name: str, kind: str) -> tuple[str, ...]:
    """Return the installed versions of package ``name``; empty when not installed."""
    if kind == ".deb":
        rc, out, _err = _run(["dpkg-query", "-W", "-f", "${db:Status-Status} ${Version}\\n", name])
        if rc != 0:
            return ()
        versions = []
        for line in out.splitlines():
            status, _, version = line.partition(" ")
            if status == "installed" and version:
                versions.append(version.strip())
        return tuple(versions)
    rc, out, _err = _run(["rpm", "-q", "--qf", f"{_RPM_VERSION_FORMAT}\\n", name])
    if rc != 0:
        return ()
    return tuple(line.strip() for line in out.splitlines() if line.strip())


def install_command(manager: str, path: str | Path) -> str:
    """Return ``sudo <manager> install <absolute path>`` with shell quoting."""
    return f"sudo {manager} install {shlex.quote(str(Path(path).absolute()))}"


def remove_command(manager: str, name: str) -> str:
    """Return ``sudo <manager> remove <package>`` with shell quoting."""
    return f"sudo {manager} remove {shlex.quote(name)}"


def confirm_install_command(
    path: str | Path, context: str | None = None, *, origin: str | None = None, sha256: str | None = None
) -> str:
    """Return the ``gitnest install --confirm`` command for ``path``.

    ``context`` is the ``PROVIDER/OWNER/REPO/TAG`` release target for sources outside
    the downloaded layout; it is passed with ``--untrusted --from``. ``origin`` (the
    download URL) is passed with ``--origin`` so the confirmed record keeps it.
    ``sha256`` (the verified digest) is passed with ``--sha256``, so the confirmation
    hashes the file again and records it as verified.
    """
    options = ["--confirm"]
    if context is not None:
        options += ["--untrusted", "--from", shlex.quote(context)]
    if origin is not None:
        options += ["--origin", shlex.quote(origin)]
    if sha256 is not None:
        options += ["--sha256", sha256]
    return f"gitnest install {' '.join(options)} {shlex.quote(str(Path(path).absolute()))}"


def install_handoff_command(
    manager: str, path: str | Path, context: str | None = None, *, origin: str | None = None, sha256: str | None = None
) -> str:
    """Return ``<install> && <confirm>`` so the confirmation runs only if the install succeeds."""
    confirm = confirm_install_command(path, context, origin=origin, sha256=sha256)
    return f"{install_command(manager, path)} && {confirm}"


def confirm_uninstall_command(repo_key: str, install_id: str) -> str:
    """Return ``gitnest uninstall --confirm PROVIDER/OWNER/REPO --id ID``, which deletes the record."""
    return f"gitnest uninstall --confirm {shlex.quote(repo_key)} --id {shlex.quote(install_id)}"


def uninstall_handoff_command(manager: str, name: str, repo_key: str, install_id: str) -> str:
    """Return ``<remove> && <confirm>`` so the confirmation runs only if the removal succeeds."""
    return f"{remove_command(manager, name)} && {confirm_uninstall_command(repo_key, install_id)}"
