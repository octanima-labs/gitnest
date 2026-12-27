"""Handoff commands for Windows installers (``.msi`` files and installer ``.exe`` files).

gitnest never runs Windows installers: they may need administrator rights or a
person at the wizard. It builds a PowerShell command line that runs the installer,
waits for it, and then records it with ``gitnest install --confirm``. Front ends may
run the installer with their own arguments instead and run only the confirm part.

``Start-Process -Wait`` waits for the installer in Windows PowerShell 5.1 and in
PowerShell 7; the steps are joined with ``;`` because 5.1 has no ``&&``. Paths and
values are PowerShell single-quoted strings, with ``'`` doubled.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from pathlib import Path

_POWERSHELL_BARE = re.compile(r"[A-Za-z0-9_./\\:=-]+")
"""Tokens PowerShell passes to a native program unchanged without quotes: no spaces, quotes,
``@`` (splatting), ``$`` (variables), ``,`` (arrays), ``;``, parentheses, braces, or backticks."""


def quote(text: str) -> str:
    """Return ``text`` as a PowerShell single-quoted string, doubling every ``'``."""
    return "'" + text.replace("'", "''") + "'"


def command_line(command: Sequence[str], *, powershell: bool) -> str:
    """Return ``command`` (program and arguments) as a line to paste into a shell.

    With ``powershell``, tokens that PowerShell would change are single-quoted (``'`` doubled),
    and a quoted program is prefixed with the ``&`` call operator, so ``& 'C:\\Program Files\\x.exe'
    -m pip`` runs as written in Windows PowerShell 5.1 and PowerShell 7. Otherwise the POSIX
    shell form of :func:`shlex.join`.
    """
    if not powershell:
        return shlex.join(command)
    tokens = [token if token != "--" and _POWERSHELL_BARE.fullmatch(token) else quote(token) for token in command]
    if tokens and tokens[0].startswith("'"):
        tokens[0] = f"& {tokens[0]}"
    return " ".join(tokens)


def _absolute(path: str | Path) -> str:
    return str(Path(path).absolute())


def installer_command(path: str | Path) -> str:
    """Return the PowerShell command that runs the installer ``path`` and waits for it.

    ``.msi`` files run through ``msiexec /i``; other files run directly.
    """
    target = _absolute(path)
    if target.lower().endswith(".msi"):
        # msiexec gets one argument string, so the path keeps double quotes inside the PowerShell string.
        msi_argument = quote('"' + target + '"')
        return f"Start-Process -Wait -FilePath msiexec -ArgumentList '/i', {msi_argument}"
    return f"Start-Process -Wait -FilePath {quote(target)}"


def confirm_command(
    path: str | Path, context: str | None = None, *, origin: str | None = None, sha256: str | None = None
) -> str:
    """Return the ``gitnest install --confirm`` command for the installer ``path``, quoted for PowerShell.

    ``context`` is the ``PROVIDER/OWNER/REPO/TAG`` release target for sources outside the
    downloaded layout, passed with ``--untrusted --from``. ``origin`` (the download URL) is
    passed with ``--origin`` so the confirmed record keeps it. ``sha256`` (the verified digest)
    is passed with ``--sha256``, so the confirmation hashes the file again and records it as verified.
    """
    parts = ["gitnest", "install", "--confirm", quote(_absolute(path))]
    if context is not None:
        parts += ["--untrusted", "--from", quote(context)]
    if origin is not None:
        parts += ["--origin", quote(origin)]
    if sha256 is not None:
        parts += ["--sha256", sha256]
    return " ".join(parts)


def handoff_command(
    path: str | Path, context: str | None = None, *, origin: str | None = None, sha256: str | None = None
) -> str:
    """Return ``<installer>; <confirm>``: run the installer, wait for it, then record it."""
    return f"{installer_command(path)}; {confirm_command(path, context, origin=origin, sha256=sha256)}"
