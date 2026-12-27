"""SHA-256 verification of release files: digest values, checksum files, and outcomes.

gitnest verifies every file it downloads, reuses, or installs against the first available
expected digest, in this order:

1. ``user``: a digest given with ``--sha256`` (``sha256=`` in the library);
2. ``forge``: the digest the forge publishes for the asset (GitHub, for assets uploaded
   since June 2025);
3. ``checksum-file``: a per-asset checksum file of the same release (``ASSET.sha256`` or
   ``ASSET.sha256sum``), else the release-wide checksum files (names containing
   ``sha256sums`` or ``checksums``, such as ``SHA256SUMS`` or ``tool_1.0_checksums.txt``).

This module holds the pure parts: parsing digests and checksum files, hashing local files,
and the :class:`Verification` outcome stored in install records. It makes no network
requests; :meth:`gitnest.remotes.ReleaseRemote.expected_digest` fetches checksum files.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SOURCE_USER = "user"
"""The expected digest came from ``--sha256``."""
SOURCE_FORGE = "forge"
"""The expected digest is the one the forge publishes for the asset."""
SOURCE_CHECKSUM_FILE = "checksum-file"
"""The expected digest came from a checksum file attached to the release."""
SOURCES = (SOURCE_USER, SOURCE_FORGE, SOURCE_CHECKSUM_FILE)

STATUS_VERIFIED = "verified"
"""The file matched an expected digest."""
STATUS_UNVERIFIED = "unverified"
"""No expected digest existed; the file's own digest is still known."""
STATUS_UNKNOWN = "unknown"
"""Nothing is known: records of earlier gitnest versions and directory installs (``.app``)."""

CHECKSUM_FILE_MAX_BYTES = 1024 * 1024
"""Largest checksum file gitnest reads (1 MiB, after content decoding)."""
CHECKSUM_FILES_PER_RESOLUTION = 8
"""Most checksum files one digest resolution reads, across per-asset and release-wide files."""
HASH_CHUNK_SIZE = 1024 * 1024

PER_ASSET_SUFFIXES = (".sha256", ".sha256sum")
"""``ASSET`` plus one of these names a per-asset checksum file."""
RELEASE_CHECKSUM_MARKERS = ("sha256sums", "checksums")
"""A release-wide checksum file's lower-cased name contains one of these."""
SIGNATURE_SUFFIXES = (".sig", ".asc", ".minisig", ".pem", ".crt", ".cert", ".sigstore", ".sigstore.json")
"""Signature and certificate files are never read as checksum files."""

DIGEST_FORMAT = "64 hexadecimal characters, optionally prefixed with sha256:"
_HEX64 = re.compile(r"[0-9a-fA-F]{64}")
_GNU_LINE = re.compile(r"(?P<hash>[0-9a-fA-F]+)\s+\*?(?P<name>.+)")
_BSD_LINE = re.compile(r"SHA256\s*\((?P<name>.+)\)\s*=\s*(?P<hash>[0-9a-fA-F]+)", re.IGNORECASE)


def parse_sha256(text: str) -> str:
    """Return ``text`` as a lower-case SHA-256 hex digest.

    Accepts 64 hexadecimal characters in any case, optionally prefixed with ``sha256:``
    (as GitHub reports digests); surrounding whitespace is ignored.

    :raises ValueError: explaining the expected format for any other value.
    """
    value = text.strip()
    prefix, separator, rest = value.partition(":")
    if separator and prefix.lower() == "sha256":
        value = rest
    if not _HEX64.fullmatch(value):
        raise ValueError(f"Invalid SHA-256 digest {text!r}: expected {DIGEST_FORMAT}")
    return value.lower()


def file_sha256(path: str | Path) -> str:
    """Return the lower-case SHA-256 hex digest of the file at ``path``, read in chunks."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        while chunk := file.read(HASH_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class ExpectedDigest:
    """The digest a file must have and where it came from.

    ``source`` is ``user``, ``forge``, or ``checksum-file``; ``checksum_file`` names the
    checksum file for ``checksum-file`` and is ``None`` otherwise.
    """

    sha256: str
    source: str
    checksum_file: str | None = None

    def describe(self) -> str:
        """Return the source for messages: ``forge``, ``user``, or ``checksum-file SHA256SUMS``."""
        return f"{self.source} {self.checksum_file}" if self.checksum_file else self.source


@dataclass(frozen=True)
class Verification:
    """The verification outcome of a downloaded or installed file.

    ``status`` is ``verified`` (``source`` and, for checksum files, ``checksum_file`` say
    what it matched), ``unverified`` (no expected digest existed), or ``unknown`` (records
    of earlier gitnest versions and directory installs). ``sha256`` is the file's computed
    digest, ``None`` when unknown. The fields belong to the CLI ``--yaml`` contract (the
    "Verification" mapping).
    """

    status: str
    source: str | None = None
    checksum_file: str | None = None
    sha256: str | None = None

    @classmethod
    def checked(cls, actual: str, expected: ExpectedDigest | None) -> Verification:
        """Return the outcome of a file with digest ``actual`` that matched ``expected`` (``None``: unverified)."""
        if expected is None:
            return cls(STATUS_UNVERIFIED, sha256=actual)
        return cls(STATUS_VERIFIED, expected.source, expected.checksum_file, actual)

    @classmethod
    def unknown(cls) -> Verification:
        """Return the outcome of a file whose digest is unknown."""
        return cls(STATUS_UNKNOWN)

    @property
    def verified(self) -> bool:
        """Whether the file matched an expected digest."""
        return self.status == STATUS_VERIFIED

    def label(self) -> str:
        """Return ``verified (forge)``, ``verified (checksum-file SHA256SUMS)``, ``unverified``, or ``unknown``."""
        if not self.verified:
            return self.status
        source = f"{self.source} {self.checksum_file}" if self.checksum_file else self.source
        return f"{self.status} ({source})"

    def as_record(self) -> dict[str, Any]:
        """Return the install record keys ``sha256``, ``digest_source``, and ``checksum_file``."""
        return {"sha256": self.sha256, "digest_source": self.source, "checksum_file": self.checksum_file}

    @classmethod
    def from_record(cls, data: Mapping[str, Any]) -> Verification:
        """Read the outcome from an install record mapping; missing keys load as ``unknown``.

        A record without a digest is ``unknown``; with a digest and a source it is ``verified``,
        with a digest and no source ``unverified``.
        """
        sha256 = data.get("sha256")
        if not isinstance(sha256, str) or not sha256:
            return cls.unknown()
        source = data.get("digest_source")
        checksum_file = data.get("checksum_file")
        if isinstance(source, str) and source:
            return cls(STATUS_VERIFIED, source, str(checksum_file) if checksum_file else None, sha256)
        return cls(STATUS_UNVERIFIED, sha256=sha256)

    def report(self) -> dict[str, Any]:
        """Return the YAML ``verification`` mapping: ``status``, ``source``, ``checksum_file``, ``sha256``."""
        return {"status": self.status, "source": self.source, "checksum_file": self.checksum_file, "sha256": self.sha256}


class DigestMismatchError(ValueError):
    """A file's SHA-256 digest differs from the expected digest; nothing was installed.

    ``name`` is the file name, ``expected`` the expected digest and its source, ``actual``
    the computed digest.
    """

    def __init__(self, name: str, expected: ExpectedDigest, actual: str) -> None:
        super().__init__(
            f"SHA-256 mismatch for {name}: expected {expected.sha256} ({expected.describe()}), got {actual}"
        )
        self.name = name
        self.expected = expected
        self.actual = actual


class DigestConflictError(ValueError):
    """Checksum entries for one file disagree; ``entries`` lists ``(checksum file, digest)`` pairs."""

    def __init__(self, name: str, entries: Sequence[tuple[str, str]]) -> None:
        listed = ", ".join(f"{file}: {digest}" for file, digest in entries)
        super().__init__(
            f"Checksum files disagree about {name} ({listed}). Pass --sha256 with the digest you trust."
        )
        self.name = name
        self.entries = tuple(entries)


class DigestRequiredError(ValueError):
    """Verification is required (``--require-digest``, ``REQUIRE_DIGEST``) and no digest is available."""

    def __init__(self, name: str, reason: str | None = None) -> None:
        detail = reason or "no --sha256, forge digest, or checksum file lists it"
        super().__init__(
            f"No SHA-256 digest is available for {name} ({detail}), and verification is required. "
            "Pass --sha256 with the digest you trust."
        )
        self.name = name


class ChecksumFileError(ValueError):
    """A checksum file could not be used: too large, not UTF-8, or over the per-resolution file budget."""


def per_asset_checksum_names(asset: str) -> tuple[str, ...]:
    """Return the per-asset checksum file names of ``asset``: ``ASSET.sha256`` and ``ASSET.sha256sum``."""
    return tuple(f"{asset}{suffix}" for suffix in PER_ASSET_SUFFIXES)


def is_release_checksum_name(name: str) -> bool:
    """Return whether ``name`` is a release-wide checksum file.

    Its lower-cased name contains ``sha256sums`` or ``checksums`` (``SHA256SUMS``,
    ``checksums.txt``, ``terraform_1.9.0_SHA256SUMS``), and it is not a signature or
    certificate (``.sig``, ``.asc``, ``.minisig``, ``.pem``, ``.crt``, ``.cert``,
    ``.sigstore``, ``.sigstore.json``).
    """
    lower = name.lower()
    return any(marker in lower for marker in RELEASE_CHECKSUM_MARKERS) and not lower.endswith(SIGNATURE_SUFFIXES)


def _entry_name(name: str) -> str:
    return name.strip().removeprefix("*").removeprefix("./")


def checksum_entries(text: str, asset_name: str, *, per_asset: bool = False) -> list[str]:
    """Return every SHA-256 digest ``text`` lists for ``asset_name``, lower-cased, in file order.

    Reads GNU lines (``HASH  NAME``, ``HASH *NAME``) and BSD lines (``SHA256 (NAME) = HASH``).
    Names match exactly after removing a leading ``*`` and ``./``. Entries whose hash is not
    64 hexadecimal characters (SHA-512, MD5) are ignored. With ``per_asset``, a line holding
    only a hash also counts, as in ``ASSET.sha256`` files.
    """
    found: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if per_asset and _HEX64.fullmatch(line):
            found.append(line.lower())
            continue
        match = _BSD_LINE.fullmatch(line) or _GNU_LINE.fullmatch(line)
        if match is None or not _HEX64.fullmatch(match["hash"]):
            continue
        if _entry_name(match["name"]) == asset_name:
            found.append(match["hash"].lower())
    return found


def single_digest(name: str, entries: Iterable[tuple[str, str]]) -> tuple[str, str] | None:
    """Return the one ``(checksum file, digest)`` of ``entries``, ``None`` when empty.

    :raises DigestConflictError: when the entries list different digests.
    """
    listed = list(entries)
    if not listed:
        return None
    if len({digest for _file, digest in listed}) > 1:
        raise DigestConflictError(name, listed)
    return listed[0]
