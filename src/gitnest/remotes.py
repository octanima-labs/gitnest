"""Provider instances, URL and release-target parsing, release queries, and downloads.

A *provider instance* is a forge gitnest can talk to: the built-in ``github``
(github.com), ``gitlab`` (gitlab.com), ``gitea``, and ``direct`` (manually downloaded
apps), plus custom configuration entries for GitHub Enterprise and self-managed GitLab
(see :func:`providers`). A :class:`Remote` names one repository on an instance;
:class:`ReleaseRemote` subclasses (:class:`Github`, :class:`Gitlab`) query its tags,
releases, and commits, choose the release asset for a platform, and download it into
``APP_DIR/PROVIDER/OWNER/REPO/TAG/FILENAME``, the trusted layout that
:func:`gitnest.utils.install` installs from.

Example::

    from gitnest import Github, Remote

    remote = Github(owner="sharkdp", repo="fd")
    print(remote.get_latest_release().tag_name)
    download = remote.download_asset()  # the asset for this machine

    target = Remote.parse_target("gitlab/gitlab-org/cli/v1.135.0/*.tar.gz")
"""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote, unquote, urlsplit

import requests
from requests.auth import AuthBase

from . import ui
from .config import CONF
from .config import app_dir as config_app_dir
from .config import require_digest as config_require_digest
from .digests import (
    CHECKSUM_FILE_MAX_BYTES,
    CHECKSUM_FILES_PER_RESOLUTION,
    SOURCE_CHECKSUM_FILE,
    SOURCE_FORGE,
    SOURCE_USER,
    ChecksumFileError,
    DigestMismatchError,
    DigestRequiredError,
    ExpectedDigest,
    Verification,
    checksum_entries,
    file_sha256,
    is_release_checksum_name,
    parse_sha256,
    per_asset_checksum_names,
    single_digest,
)
from .metadata import METADATA_FILENAME, installed_records, load_metadata
from .platforms import (
    CHANNEL_PRERELEASE,
    CHANNEL_STABLE,
    COMPOUND_ASSET_EXTENSIONS,
    AssetPreferences,
    Platform,
    SelectionInputs,
    SelectionResult,
    host_package_kinds,
    is_host_platform,
    normalize_ext,
    normalize_pattern,
    pick_asset,
    resolve_platform,
    select_assets,
)
from .preferences import load_preferences
from .sessions import get_provider_session

log = logging.getLogger(__name__)

GITHUB = "github"
GITLAB = "gitlab"
GITEA = "gitea"
DIRECT = "direct"
"""Built-in provider for apps without a supported forge; it has no release operations."""

PROVIDERS: list[str] = [GITHUB, GITLAB, GITEA, DIRECT]
PROVIDER_TYPES = (GITHUB, GITLAB, GITEA)
"""Accepted ``provider`` values of custom provider entries."""
BUILTIN_PROVIDER_URLS = {
    GITHUB: "https://github.com",
    GITLAB: "https://gitlab.com",
    GITEA: "https://gitea.com",
}
BUILTIN_API_URLS = {
    GITHUB: "https://api.github.com",
    GITLAB: "https://gitlab.com/api/v4",
    GITEA: "https://gitea.com/api/v1",
}
DEFAULT_API_PATHS = {GITHUB: "/api/v3", GITLAB: "/api/v4", GITEA: "/api/v1"}
"""API location of a custom provider without ``api_url``, relative to its ``url``."""
TOKEN_ENV_VARS: dict[str, tuple[str, ...]] = {GITHUB: ("GH_TOKEN", "GITHUB_TOKEN"), GITLAB: ("GITLAB_TOKEN",)}
"""Environment variables that supply a built-in instance's token, before its configuration key (as ``gh``/``glab``)."""
TARGET_FORM = "PROVIDER/OWNER/REPO[/TAG][/SELECTOR]"
NESTED_TARGET_FORM = "PROVIDER/GROUP/.../REPO/-[/TAG][/SELECTOR]"
NESTED_SEPARATOR = "-"
"""Target segment that closes a nested project path, as ``/-/`` does in GitLab URLs."""
NESTED_OWNER_TYPES = frozenset({GITLAB, DIRECT})
"""Provider types whose owners may span several segments (nested groups)."""
OWNER_DIR_SEPARATOR = "~"
"""Joins nested owner segments in directory names; invalid in forge path names."""
PATTERN_CHARS = frozenset("*?[")
RELEASE_DRAFT = "draft"
RELEASE_PRERELEASE = "prerelease"
RELEASE_STABLE = "stable"
RELEASE_UPCOMING = "upcoming"
"""A GitLab release whose release date is in the future."""
DOWNLOAD_SOURCE_ASSET = "asset"
DOWNLOAD_SOURCE_ARCHIVE = "archive"
DOWNLOAD_CHUNK_SIZE = 1024 * 1024
PARTIAL_SUFFIX = ".part"
"""Suffix of a download in progress (``FILENAME.RANDOM.part``); the file gets its final name once verified."""
CHECKSUM_READ_CHUNK = 64 * 1024
ARCHIVE_EXTENSIONS = {".zip", ".tar.gz", ".tgz"}
COMPOUND_EXTENSIONS = COMPOUND_ASSET_EXTENSIONS
RESERVED_CONFIG_KEYS = {"APP_DIR", "BIN_DIR", "KEEP_VERSIONS", "REQUIRE_DIGEST", "assets", GITHUB, GITLAB, GITEA, DIRECT}
"""Top-level configuration keys that never define a custom provider, even with ``url`` and ``provider``."""


@dataclass(frozen=True)
class CommitInfo:
    """A commit: full ``sha``, ``message``, and ``date`` (ISO 8601, as the provider reports it).

    GitHub reports the committer date, GitLab the authored date. ``str()`` gives
    ``(SHA) MESSAGE (DATE)``.
    """

    sha: str
    message: str
    date: str

    def __str__(self) -> str:
        return f"({self.sha}) {self.message} ({self.date})"


@dataclass(frozen=True)
class CommitTarget:
    """The repository and commit ID a commit URL names (see :meth:`Remote.parse_commit_url`)."""

    remote: Remote
    commit_id: str


@dataclass(frozen=True)
class RemoteURLTarget:
    """What a URL or release target names.

    ``kind`` is ``repo``, ``commit``, ``tag``, ``release``, ``asset``, or ``archive``.
    ``ext`` is the archive extension of archive URLs, the extension of asset URLs, or
    the extension selector of a release target; ``pattern`` is a release target's
    asset-name pattern selector.
    """

    remote: Remote
    kind: str
    commit_id: str | None = None
    tag: str | None = None
    filename: str | None = None
    ext: str | None = None
    latest: bool = False
    pattern: str | None = None


@dataclass(frozen=True)
class ProviderInfo:
    """A provider instance gitnest knows: ``name`` names directories and records, ``type`` its API.

    ``base_url`` is the instance's web URL and ``api_url`` its API root; both are
    ``None`` for :data:`DIRECT`, which no URL resolves to. ``token_key`` is the
    configuration key holding the instance's token (``github.token``, ``NAME.token``).
    ``token_env`` lists the environment variables that supply the token, in order of
    precedence, ahead of ``token_key``: ``GH_TOKEN`` and ``GITHUB_TOKEN`` for the built-in
    ``github``, ``GITLAB_TOKEN`` for the built-in ``gitlab``, and none for any other
    instance (custom GitHub and GitLab instances included).
    """

    name: str
    type: str
    base_url: str | None
    api_url: str | None = None
    token_key: str | None = None
    token_env: tuple[str, ...] = ()


@dataclass(frozen=True)
class TagInfo:
    """A Git tag: its ``name``, the commit ``sha`` it points to, and the provider's ``raw`` payload.

    ``url`` locates the tagged object: the API URL on GitHub, the commit's web URL on GitLab.
    """

    name: str
    sha: str
    url: str
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class AssetInfo:
    """A release file. ``name`` is the file name used for selection and saving.

    ``size`` is ``None`` when the provider does not report it (GitLab). ``label`` is the
    provider's display label (a GitLab link name) when it differs from ``name``.
    ``download_url`` is the browser URL, recorded as the install origin. ``digest`` is the
    lower-case SHA-256 hex digest the forge publishes for the file (GitHub, for assets
    uploaded since June 2025), else ``None``.
    """

    id: int
    name: str
    size: int | None
    download_url: str
    content_type: str | None
    created_at: str | None
    updated_at: str | None
    raw: Mapping[str, Any]
    label: str | None = None
    digest: str | None = None


@dataclass(frozen=True)
class ReleaseInfo:
    """A release. ``id`` is ``None`` for providers without release ids (GitLab).

    ``classification`` is ``draft``, ``prerelease``, ``stable``, or ``upcoming``.
    """

    id: int | None
    tag_name: str
    name: str | None
    url: str
    created_at: str | None
    published_at: str | None
    classification: str
    assets: tuple[AssetInfo, ...]
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class DownloadInfo:
    """A release file stored under ``APP_DIR/provider/owner/repo/tag/filename``.

    ``reused`` is true when an existing file was kept instead of downloaded.
    ``selection`` records the inputs used to choose the asset, when any.
    ``verification`` is the file's SHA-256 outcome (``verified`` or ``unverified``, with its
    computed digest); :func:`gitnest.utils.install` carries it into the install record.
    """

    path: Path
    source_url: str
    filename: str
    tag_name: str
    source: str
    size: int
    release: ReleaseInfo
    asset: AssetInfo | None
    reused: bool = False
    selection: SelectionInputs | None = None
    verification: Verification | None = None


@dataclass(frozen=True)
class DigestPlan:
    """The digest a download would be verified against, as dry runs report it.

    ``expected`` is ``None`` when the file would be unverified; ``required`` is whether
    verification is required, so ``blocked`` means the download would fail for lack of a digest.
    """

    expected: ExpectedDigest | None
    required: bool = False

    @property
    def blocked(self) -> bool:
        """Whether required verification would refuse the file."""
        return self.required and self.expected is None

    def report(self) -> dict[str, Any]:
        """Return the YAML ``digest`` mapping: ``source``, ``checksum_file``, ``expected``, ``required``, ``blocked``."""
        expected = self.expected
        return {
            "source": expected.source if expected else None,
            "checksum_file": expected.checksum_file if expected else None,
            "expected": expected.sha256 if expected else None,
            "required": self.required,
            "blocked": self.blocked,
        }


@dataclass(frozen=True)
class AssetResolution:
    """What a download would fetch, resolved without transferring the file.

    Exactly one of these describes the outcome: ``asset`` for an asset named by
    URL, ``source_url`` without ``asset`` for a source archive (requested or as a
    fallback), or ``selection`` for platform-based selection, whose candidates
    may be zero, one, or several. ``digest`` is the digest plan of the selected file, set by
    :meth:`ReleaseRemote.plan_digest`; ``None`` before that and when no single file is selected.
    """

    release: ReleaseInfo
    inputs: SelectionInputs
    selection: SelectionResult[AssetInfo] | None = None
    asset: AssetInfo | None = None
    source_url: str | None = None
    digest: DigestPlan | None = None

    @property
    def selected_asset(self) -> AssetInfo | None:
        """The release asset a download would fetch without asking, ``None`` for source archives and ties."""
        if self.asset is not None:
            return self.asset
        if self.source_url is None and self.selection is not None:
            return self.selection.selected
        return None

    @property
    def outcome(self) -> str:
        """Return ``exact``, ``source_archive``, ``selected``, ``ambiguous``, or ``no_match``."""
        if self.asset is not None:
            return "exact"
        if self.source_url is not None:
            return "source_archive"
        if self.selection is None or not self.selection.candidates:
            return "no_match"
        return "selected" if len(self.selection.candidates) == 1 else "ambiguous"

    def report(self) -> dict[str, Any]:
        """Return a YAML-safe dry-run report covering every release asset."""
        platform = self.selection.platform if self.selection is not None else None
        selected: str | None = None
        if self.asset is not None:
            selected = self.asset.name
        elif self.source_url is None and self.selection is not None and self.selection.selected is not None:
            selected = self.selection.selected.name

        labels = {item.name: item.label for item in self.release.assets}
        assets: list[dict[str, Any]] = []
        if self.selection is not None:
            for decision in self.selection.decisions:
                if decision.name == selected:
                    status = "selected"
                elif decision.kept:
                    status = "candidate"
                else:
                    status = "excluded"
                assets.append(
                    {"name": decision.name, "label": labels.get(decision.name), "status": status, "reason": decision.reason}
                )
        else:
            for item in self.release.assets:
                if item.name == selected:
                    assets.append({"name": item.name, "label": item.label, "status": "selected", "reason": None})
                else:
                    reason = "URL names another asset" if self.asset is not None else "source archive requested"
                    assets.append({"name": item.name, "label": item.label, "status": "excluded", "reason": reason})

        candidates = (
            [item.name for item in self.selection.candidates]
            if self.selection is not None and self.source_url is None
            else ([selected] if selected else [])
        )
        return {
            "release": self.release.tag_name,
            "channel": self.inputs.channel,
            "platform": None
            if platform is None
            else {"os": platform.os, "arch": platform.arch, "libc": platform.libc},
            "ext": self.inputs.ext,
            "pattern": self.inputs.pattern,
            "filters": list(self.inputs.filters),
            "result": self.outcome,
            "selected": selected,
            "candidates": candidates,
            "source_url": self.source_url,
            "preference": self.selection.preference if self.selection is not None else None,
            "variant": self.selection.variant if self.selection is not None else None,
            "ignored_preferences": list(self.selection.ignored_preferences) if self.selection is not None else [],
            "preference_notes": list(self.selection.preference_notes) if self.selection is not None else [],
            "assets": assets,
            "digest": self.digest.report() if self.digest is not None else None,
        }


_PRERELEASE_TAG = re.compile(
    r"\d[-._]?(?:alpha|beta|rc|pre|preview|dev|nightly|snapshot|canary)(?:[-._]?\d+)*(?=$|[.\-+])"
    r"|\d(?:a|b|c|rc)\d+(?=$|[.\-+])",
    re.IGNORECASE,
)


def is_prerelease_tag(tag: str) -> bool:
    """Return whether ``tag`` has a pre-release version suffix.

    A version number followed (directly or after ``-``, ``.``, or ``_``) by ``alpha``,
    ``beta``, ``rc``, ``pre``, ``preview``, ``dev``, ``nightly``, ``snapshot``, or
    ``canary`` (optionally numbered), or directly by ``a``/``b``/``c``/``rc`` and a number
    (PEP 440), at the end of the tag or before ``.``, ``-``, or ``+``. Used for GitLab,
    which has no pre-release flag: ``v2.0.0-rc1``, ``1.2.0b2``, ``1.2.0.dev3``.
    """
    return _PRERELEASE_TAG.search(tag) is not None


def log_verification(name: str, verification: Verification) -> None:
    """Report ``verification`` of file ``name`` as a status line: success when verified, else a warning."""
    if verification.verified:
        source = f"{verification.source} {verification.checksum_file}" if verification.checksum_file else verification.source
        log.log(ui.SUCCESS, "Verified %s (%s)", name, source)
    elif verification.sha256 is not None:
        log.warning("%s is unverified: no expected SHA-256 digest is available (pass --sha256 to verify it)", name)


def _exclusive_partial(path: Path) -> tuple[Path, int]:
    """Create a new temporary file ``PATH.RANDOM.part`` for one download; return it and its open descriptor."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    while True:
        partial = path.with_name(f"{path.name}.{secrets.token_hex(4)}{PARTIAL_SUFFIX}")
        try:
            return partial, os.open(partial, flags, 0o666)
        except FileExistsError:
            continue


def _publish(partial: Path, path: Path) -> None:
    """Give the verified ``partial`` its final name ``path`` without ever replacing an existing file."""
    try:
        os.link(partial, path)
    except FileExistsError:
        raise FileExistsError(
            errno.EEXIST,
            f"Another download saved {path} first, so this download was discarded and that file was kept. "
            "Rerun the command to verify and reuse it",
            str(path),
        ) from None
    except OSError as exc:
        raise OSError(
            exc.errno,
            f"Could not save {path}: gitnest publishes verified downloads with a hard link, which the file "
            f"system of APP_DIR does not support ({exc.strerror or exc}). Set APP_DIR to a directory on another "
            "file system",
        ) from exc


def _protected_reason(path: Path) -> str | None:
    """Return why a reused download must be kept after a mismatch, or ``None`` when it is an unused cache entry.

    Files inside the directory of an installed version (active or inactive) belong to that
    version; unreadable install records keep every file.
    """
    try:
        records = installed_records(load_metadata(config_app_dir(CONF) / METADATA_FILENAME))
    except Exception:  # noqa: BLE001 - unknown ownership keeps the file
        return "the install records could not be read, so gitnest cannot tell whether an installed version uses it"
    resolved = path.resolve(strict=False)
    for record in records:
        if resolved.is_relative_to(record.destination.resolve(strict=False)):
            return f"it is part of the installed version {record.repo_key} {record.tag}"
    return None


def _same_file(before: os.stat_result, path: Path) -> bool:
    """Return whether ``path`` is still the file ``before`` describes (same inode, size, and modification time)."""
    try:
        after = path.stat()
    except OSError:
        return False
    return (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) == (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    )


def _forge_sha256(value: object) -> str | None:
    """Return the hex digest of a forge ``digest`` field such as ``sha256:HEX``; ``None`` for other algorithms."""
    if not isinstance(value, str) or not value.lower().startswith("sha256:"):
        return None
    try:
        return parse_sha256(value)
    except ValueError:
        return None


class NoReleaseError(ValueError):
    """No release fits the requested channel; ``only_prereleases`` when pre-releases exist."""

    def __init__(self, message: str, *, only_prereleases: bool = False) -> None:
        super().__init__(message)
        self.only_prereleases = only_prereleases


def _conf_roots() -> set[str]:
    """Return the top-level configuration keys.

    The ``get`` call loads the files first (``CONF`` defers loading). Confease has no public
    listing of keys, so this reads ``_entries``; test fakes of ``CONF`` provide it too.
    """
    CONF.get("APP_DIR")
    return {entry.key.split(".", maxsplit=1)[0] for entry in getattr(CONF, "_entries", ())}


def _validate_provider_name(name: str) -> str:
    if not name or name.startswith(".") or "/" in name or "\\" in name:
        raise ValueError(
            f"Invalid custom provider name in configuration: {name!r}. Provider names become directory "
            "names under APP_DIR, so they cannot be empty, start with '.', or contain a path separator."
        )
    return name


def _builtin_info(name: str) -> ProviderInfo:
    return ProviderInfo(
        name=name,
        type=name,
        base_url=BUILTIN_PROVIDER_URLS[name],
        api_url=BUILTIN_API_URLS[name],
        token_key=f"{name}.token",
        token_env=TOKEN_ENV_VARS.get(name, ()),
    )


def token_for(info: ProviderInfo) -> tuple[str, str] | None:
    """Return the token of instance ``info`` and its source, or ``None`` when it has none.

    The environment variables of ``info.token_env`` are checked in order, then the
    configuration key ``info.token_key``. Surrounding whitespace is ignored and a value
    that is empty after trimming counts as unset. The source is the variable name or the
    configuration key, for messages; never print the token itself.
    """
    for name in info.token_env:
        value = os.environ.get(name, "").strip()
        if value:
            return value, name
    if info.token_key:
        value = str(CONF.get(info.token_key) or "").strip()
        if value:
            return value, info.token_key
    return None


def _token_hint(info: ProviderInfo) -> str:
    """Return where to set the token of ``info``: the configuration key, plus its first variable."""
    hint = f"{info.token_key} with gitnest config"
    return f"{hint}, or {info.token_env[0]}," if info.token_env else hint


def _rejected_token(info: ProviderInfo, message: str) -> str:
    """Return the explanation of a 401 from ``info``, naming the source of the rejected token."""
    found = token_for(info)
    if found is not None and found[1] in info.token_env:
        return f"{info.name} rejected the token from {found[1]} ({message}). Check or unset {found[1]}."
    return f"{info.name} rejected the configured token ({message}). Check {info.token_key} with gitnest config."


def _custom_info(name: str, url: str, provider: str) -> ProviderInfo:
    if provider not in PROVIDER_TYPES:
        raise ValueError(
            f"Invalid provider type in configuration entry {name!r}: {provider!r}. "
            f"Use one of: {', '.join(PROVIDER_TYPES)}."
        )
    base_url = url.rstrip("/")
    api_url = CONF.get(f"{name}.api_url")
    return ProviderInfo(
        name=name,
        type=provider,
        base_url=base_url,
        api_url=api_url.rstrip("/") if isinstance(api_url, str) and api_url else base_url + DEFAULT_API_PATHS[provider],
        token_key=f"{name}.token",
    )


def providers() -> dict[str, ProviderInfo]:
    """Return the known provider instances by name: the built-ins plus configured custom providers.

    The built-ins are ``github``, ``gitlab``, ``gitea``, and ``direct`` (apps without a
    supported forge, installed from manually downloaded files). A custom provider is a
    top-level configuration entry with ``url`` and ``provider`` keys, plus optional
    ``api_url`` (default ``url`` + ``/api/v3`` for ``github``, ``/api/v4`` for ``gitlab``,
    ``/api/v1`` for ``gitea``) and ``token``; its entry name becomes the provider name.
    Entries named after a built-in never define a custom provider.

    :raises ValueError: when a custom provider name cannot be used as a directory name,
        or its ``provider`` is not one of :data:`PROVIDER_TYPES`.
    """
    registry = {name: _builtin_info(name) for name in BUILTIN_PROVIDER_URLS}
    registry[DIRECT] = ProviderInfo(name=DIRECT, type=DIRECT, base_url=None)
    for root in sorted(_conf_roots() - RESERVED_CONFIG_KEYS):
        url = CONF.get(f"{root}.url")
        provider = CONF.get(f"{root}.provider")
        if isinstance(url, str) and isinstance(provider, str):
            name = _validate_provider_name(root)
            registry[name] = _custom_info(name, url, provider)
    return registry


def _remote_for_info(info: ProviderInfo, owner: str | None, repo: str | None) -> Remote:
    remote_class = _REMOTE_CLASSES.get(info.type)
    if remote_class is None or info.base_url is None:
        return Remote(base_url=info.base_url, provider=info.type, owner=owner, repo=repo, name=info.name)
    return remote_class(info=info, owner=owner, repo=repo)


def remote_for(provider: str, owner: str, repo: str) -> Remote:
    """Return the remote for ``owner/repo`` on the provider instance named ``provider``.

    Providers whose type gitnest implements (built-in or custom) return a
    :class:`ReleaseRemote`, such as :class:`Github` for ``github`` and GitHub Enterprise
    instances; other providers return a :class:`Remote` without release operations.

    :raises ValueError: when ``provider`` is not a known provider name.
    """
    registry = providers()
    info = registry.get(provider)
    if info is None:
        raise ValueError(f"Unknown provider: {provider}. Known providers: {', '.join(sorted(registry))}")
    return _remote_for_info(info, owner, repo)


def require_release_support(remote: Remote, command: str) -> ReleaseRemote:
    """Return ``remote`` when gitnest supports its release operations, else raise ``ValueError``.

    Call it before any network access. For :data:`DIRECT` the error explains that direct
    apps have no forge and how to install a manually downloaded file; for other providers
    it names the provider.

    :param command: what the user asked for, such as ``Download``, used in the message.
    """
    if isinstance(remote, ReleaseRemote):
        return remote
    if remote.name == DIRECT:
        context = "direct/OWNER/REPO/TAG"
        if remote._owner and remote._repo:
            context = format_target(DIRECT, remote._owner, remote._repo, "TAG")
        raise ValueError(
            f"{command} is not available for the direct provider: direct apps are downloaded manually "
            f"and have no forge to query. Install the downloaded file with: "
            f"gitnest install --untrusted --from {context} PATH"
        )
    raise ValueError(f"{command} is not implemented for provider: {remote.name}")


def path_segment(value: str, name: str) -> str:
    """Return ``value`` when it is usable as one directory or file name, else raise ``ValueError``."""
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError(f"Invalid {name} path segment: {value!r}")
    return value


def tag_dir_name(tag: str) -> str:
    """Return the directory name of ``tag``: ``/`` becomes ``-``."""
    return path_segment(tag.replace("/", "-"), "tag")


def _owner_segments(owner: str) -> list[str]:
    segments = owner.split("/")
    for segment in segments:
        path_segment(segment, "owner")
        if OWNER_DIR_SEPARATOR in segment:
            raise ValueError(f"Invalid owner segment {segment!r}: owners cannot contain {OWNER_DIR_SEPARATOR!r}")
    return segments


def owner_dir_name(owner: str) -> str:
    """Return the directory name of ``owner``: nested owners (``group/sub``) become ``group~sub``.

    :raises ValueError: for empty, ``.``/``..``, or ``~``-containing segments.
    """
    return OWNER_DIR_SEPARATOR.join(_owner_segments(owner))


def owner_from_dir(name: str) -> str:
    """Return the owner stored in directory ``name``: ``group~sub`` becomes ``group/sub``."""
    return name.replace(OWNER_DIR_SEPARATOR, "/")


def check_owner(info: ProviderInfo, owner: str) -> str:
    """Return ``owner`` when provider ``info`` accepts it, else raise ``ValueError``.

    Every segment must be a valid directory name without ``~``. Owners with several
    segments (nested groups) are accepted for :data:`NESTED_OWNER_TYPES` only.
    """
    if len(_owner_segments(owner)) > 1 and info.type not in NESTED_OWNER_TYPES:
        raise ValueError(f"Provider {info.name} does not support nested groups: {owner}")
    return owner


def format_target(provider: str, owner: str, repo: str, tag: str | None = None) -> str:
    """Return the release target ``PROVIDER/OWNER/REPO[/TAG]``, with ``/-`` after nested projects."""
    parts = [provider, owner, repo]
    if "/" in owner:
        parts.append(NESTED_SEPARATOR)
    if tag is not None:
        parts.append(tag)
    return "/".join(parts)


def parse_from_target(text: str) -> tuple[str, str, str, str]:
    """Parse the release a local file belongs to, ``PROVIDER/OWNER/REPO/TAG`` (``--from``).

    Returns provider, owner, repository, and tag. Nested GitLab groups use the ``/-/`` form of
    :meth:`Remote.parse_release_target`.

    :raises ValueError: for a URL, a selector, a missing tag, or an unknown provider.
    """
    if Remote.is_url(text):
        raise ValueError(f"--from takes a release target PROVIDER/OWNER/REPO/TAG, not a URL: {text}")
    target = Remote.parse_release_target(text)
    if target.ext is not None or target.pattern is not None or text.endswith("/*"):
        raise ValueError(f"--from names a release, not an asset; drop the selector: {text}")
    if target.tag is None:
        raise ValueError(f"--from needs a tag: PROVIDER/OWNER/REPO/TAG, got {text}")
    owner, repo = target.remote._repo_path()
    return target.remote.name or GITHUB, owner, repo, target.tag


def release_dir(app_dir: Path, provider: str, owner: str, repo: str, tag: str) -> Path:
    """Return ``app_dir/provider/owner-dir/repo/tag-dir``, validating every segment.

    Nested owners use :func:`owner_dir_name`, so every release stays at the same depth.
    """
    return app_dir.joinpath(
        path_segment(provider, "provider"),
        owner_dir_name(owner),
        path_segment(repo, "repo"),
        tag_dir_name(tag),
    )


def _url_parts(url: str) -> list[str]:
    return [unquote(part) for part in urlsplit(url).path.split("/") if part]


def _prefix_match(url: str, base: str, *, any_scheme: bool = False) -> list[str] | None:
    """Return the path parts of ``url`` after ``base`` when ``url`` lives under ``base``."""
    split, base_split = urlsplit(url), urlsplit(base)
    if not any_scheme and split.scheme != base_split.scheme:
        return None
    if (split.hostname or "").lower() != (base_split.hostname or "").lower() or split.port != base_split.port:
        return None
    parts, prefix = _url_parts(url), _url_parts(base)
    if parts[: len(prefix)] != prefix:
        return None
    return parts[len(prefix) :]


def _builtin_bases(info: ProviderInfo, *, api: bool) -> list[str]:
    assert info.base_url is not None
    split = urlsplit(info.base_url)
    bases = [info.base_url, f"{split.scheme}://www.{split.netloc}"]
    if api and info.api_url is not None:
        bases.append(info.api_url)
    return bases


def provider_for_url(url: str, *, api: bool = False) -> tuple[ProviderInfo, list[str]] | None:
    """Return the provider instance serving ``url`` and the URL path parts after its root.

    Custom providers match when the scheme, host, and port equal those of their ``url`` and
    the path starts with its path; the longest path wins. Built-in providers match only
    their own host (``github.com``, ``gitlab.com``, ``gitea.com``, with or without
    ``www.``). With ``api=True``, API roots (``api_url``) match too.
    Returns ``None`` for other hosts.
    """
    if not Remote.is_url(url):
        return None
    registry = providers()
    best: tuple[ProviderInfo, list[str]] | None = None
    for info in registry.values():
        if info.name in BUILTIN_PROVIDER_URLS or info.base_url is None:
            continue
        candidates = [info.base_url] + ([info.api_url] if api and info.api_url else [])
        for base in candidates:
            rest = _prefix_match(url, base)
            if rest is not None and (best is None or len(rest) < len(best[1])):
                best = (info, rest)
    if best is not None:
        return best
    for name in BUILTIN_PROVIDER_URLS:
        info = registry[name]
        for base in _builtin_bases(info, api=api):
            rest = _prefix_match(url, base, any_scheme=True)
            if rest is not None:
                return info, rest
    return None


def _unknown_host_error(url: str) -> ValueError:
    split = urlsplit(url)
    host = (split.hostname or split.netloc).lower()
    labels = [label for label in host.split(".") if label]
    name = labels[-2] if len(labels) >= 2 else (labels[0] if labels else "")
    if not re.fullmatch(r"[a-z][a-z0-9_-]*", name) or name in RESERVED_CONFIG_KEYS:
        name = "my-forge"
    guessed = next((kind for kind in PROVIDER_TYPES if kind in host), None)
    provider = guessed or f"TYPE    # one of {', '.join(PROVIDER_TYPES)}"
    return ValueError(
        f"No provider is configured for host {host}. Add a custom provider with gitnest config, for example:\n"
        f"{name}:\n  url: {split.scheme}://{split.netloc}\n  provider: {provider}"
    )


class Remote:
    """A repository on a provider instance, and the parsers for URLs and release targets.

    Plain ``Remote`` objects name repositories on providers whose release operations gitnest
    does not implement (``direct``, ``gitea``); their query methods raise
    ``NotImplementedError``. :class:`ReleaseRemote` subclasses implement them. Build remotes
    with :func:`remote_for`, :meth:`parse_url`, :meth:`parse_url_target`, or :meth:`parse_target`.
    """

    def __init__(
        self,
        base_url: str | None = None,
        provider: str | None = None,
        owner: str | None = None,
        repo: str | None = None,
        name: str | None = None,
    ) -> None:
        self._base_url = base_url
        self._provider = provider
        self._owner = owner
        self._repo = repo
        self._name = name or provider

    @staticmethod
    def is_url(value: str) -> bool:
        """Return whether ``value`` has a URL scheme and host (``C:\\path`` does not)."""
        split = urlsplit(value)
        return bool(split.scheme and split.netloc)

    @staticmethod
    def _resolve_url(url: str) -> tuple[Remote, list[str]] | None:
        """Return the remote a URL names and the path parts after ``OWNER/REPO``.

        :returns: ``None`` when ``url`` is not a URL or names no repository.
        :raises ValueError: when no provider instance serves the URL's host.
        """
        if not Remote.is_url(url):
            return None
        match = provider_for_url(url)
        if match is None:
            raise _unknown_host_error(url)
        info, parts = match
        split = _REMOTE_CLASSES.get(info.type, Remote)._split_url_path(parts)
        if split is None:
            return None
        owner, repo, tail = split
        return _remote_for_info(info, owner, repo), tail

    @classmethod
    def _split_url_path(cls, parts: list[str]) -> tuple[str, str, list[str]] | None:
        """Split a URL path after the instance root into owner, repository, and route parts.

        Returns ``None`` when the path names no repository. The default reads ``OWNER/REPO``.
        """
        if len(parts) < 2:
            return None
        return parts[0], parts[1], parts[2:]

    @staticmethod
    def parse_url(url: str) -> Remote | None:
        """Return the remote for the repository a URL names, or ``None`` when it names none.

        See :func:`provider_for_url` for how hosts map to provider instances.

        :raises ValueError: when no provider instance serves the URL's host; the message
            shows the custom provider entry to configure.
        """
        resolved = Remote._resolve_url(url)
        return None if resolved is None else resolved[0]

    @staticmethod
    def parse_commit_url(url: str) -> CommitTarget:
        """Return the remote and commit ID of a ``.../commit/SHA`` URL.

        :raises ValueError: for other URLs and for providers without commit tracking.
        """
        target = Remote.parse_url_target(url)
        if not isinstance(target.remote, ReleaseRemote):
            raise ValueError(f"Commit tracking is not implemented for provider: {target.remote.name}")
        if target.kind != "commit" or target.commit_id is None:
            raise ValueError(
                f"Invalid commit URL: {url}. Expected a URL ending in /commit/SHA, "
                "not a repository or release URL. "
                "Use gitnest track --repo PROVIDER/OWNER/REPO SHA if you have a commit ID."
            )
        return CommitTarget(remote=target.remote, commit_id=target.commit_id)

    @staticmethod
    def _path_parts(url: str) -> list[str]:
        split = urlsplit(url)
        if not split.scheme or not split.netloc:
            return []
        return [unquote(part) for part in split.path.strip("/").split("/") if part]

    @staticmethod
    def _ext_from_filename(filename: str) -> str | None:
        lower = filename.lower()
        for ext in COMPOUND_EXTENSIONS:
            if lower.endswith(ext):
                return filename[-len(ext) :]
        suffix = Path(filename).suffix
        return suffix or None

    @staticmethod
    def _split_archive_tag(path_tail: list[str]) -> tuple[str, str] | None:
        filename = "/".join(path_tail)
        ext = Remote._ext_from_filename(filename)
        if ext is None:
            return None
        tag = filename[: -len(ext)]
        if not tag:
            return None
        return tag, ext

    @staticmethod
    def parse_url_target(url: str) -> RemoteURLTarget:
        """Parse a repository, release, tag, asset, archive, or commit URL.

        The host selects the provider instance; the path after ``OWNER/REPO`` is read
        with the URL grammar of the instance's provider type.

        :raises ValueError: for non-URLs, unknown hosts, and URLs naming no repository.
        """
        if not Remote.is_url(url):
            raise ValueError(f"Unknown provider for URL: {url}")
        resolved = Remote._resolve_url(url)
        if resolved is None:
            raise ValueError(f"Invalid repository URL: {url}")
        remote, repo_tail = resolved
        return type(remote)._parse_url_tail(remote, repo_tail)

    @classmethod
    def _parse_url_tail(cls, remote: Remote, repo_tail: list[str]) -> RemoteURLTarget:
        """Read the URL path after ``OWNER/REPO``; providers without a grammar name the repository."""
        return RemoteURLTarget(remote=remote, kind="repo")

    @staticmethod
    def parse_target(text: str) -> RemoteURLTarget:
        """Parse a URL or a ``PROVIDER/OWNER/REPO[/TAG][/SELECTOR]`` release target.

        Arguments with a URL scheme and host go to :meth:`parse_url_target`. Other
        arguments are release targets: the first three segments name the provider,
        owner, and repository. A final segment that starts with ``.`` is an extension
        selector (like ``--ext``); one containing ``*``, ``?``, or ``[`` is an
        asset-name pattern (``*`` alone selects nothing). The segments in between form
        the tag, joined with ``/``; without them the target is the latest release.
        These rules are unambiguous because Git tag components cannot start with ``.``
        or contain those characters.
        Projects in nested groups end their path with a ``-`` segment
        (``gitlab/GROUP/SUB/REPO/-/TAG``); see :meth:`parse_release_target`.

        :returns: a ``release`` target with ``tag``, ``latest``, ``ext``, and ``pattern``.
        :raises ValueError: for unknown providers and malformed targets.
        """
        if Remote.is_url(text):
            return Remote.parse_url_target(text)
        return Remote.parse_release_target(text)

    @staticmethod
    def parse_release_target(text: str) -> RemoteURLTarget:
        """Parse a ``PROVIDER/OWNER/REPO[/TAG][/SELECTOR]`` release target.

        A segment equal to ``-`` closes a nested project path, as in GitLab URLs:
        ``PROVIDER/GROUP/SUB/REPO/-[/TAG][/SELECTOR]`` names owner ``GROUP/SUB``. Nested
        owners are accepted for :data:`NESTED_OWNER_TYPES` only. See :meth:`parse_target`
        for the tag and selector rules.
        """
        segments = text.split("/")
        registry = providers()
        if segments[0] not in registry:
            raise ValueError(
                f"Unknown provider in target {text!r}: {segments[0]}. Targets have the form {TARGET_FORM}. "
                f"Known providers: {', '.join(sorted(registry))}. Did you mean github/{text}?"
            )
        invalid = ValueError(
            f"Invalid release target {text!r}. Expected {TARGET_FORM}, e.g. github/OWNER/REPO/v1.0.0, "
            f"or {NESTED_TARGET_FORM} for projects in nested groups"
        )
        if len(segments) < 3 or any(not segment or segment in {".", ".."} for segment in segments):
            raise invalid
        provider, *path = segments
        if NESTED_SEPARATOR in path:
            index = path.index(NESTED_SEPARATOR)
            project, rest = path[:index], path[index + 1 :]
            if len(project) < 2 or NESTED_SEPARATOR in rest:
                raise invalid
            *owner_segments, repo = project
            owner = "/".join(owner_segments)
        else:
            owner, repo, *rest = path
        selector: str | None = None
        if rest and (rest[-1].startswith(".") or PATTERN_CHARS & set(rest[-1])):
            selector = rest.pop()
        if any(part.startswith(".") or PATTERN_CHARS & set(part) for part in rest):
            raise invalid
        check_owner(registry[provider], owner)
        path_segment(repo, "repo")
        tag = "/".join(rest) or None
        ext: str | None = None
        pattern: str | None = None
        if selector is not None and PATTERN_CHARS & set(selector):
            pattern = None if selector == "*" else selector
        elif selector is not None:
            ext = selector
        return RemoteURLTarget(
            remote=remote_for(provider, owner, repo),
            kind="release",
            tag=tag,
            ext=ext,
            latest=tag is None,
            pattern=pattern,
        )

    @staticmethod
    def track_commit_url(url: str) -> list[CommitInfo]:
        """Return the commit a ``.../commit/SHA`` URL names, as a one-item list.

        :raises ValueError: as :meth:`parse_commit_url` does.
        """
        target = Remote.parse_commit_url(url)
        return target.remote.track_commit(target.commit_id)

    @property
    def provider(self) -> str | None:
        """Provider type, such as ``github`` or ``gitea``."""
        return self._provider

    @property
    def name(self) -> str | None:
        """Provider name used for ``APP_DIR`` directories and install records.

        Equal to :attr:`provider` for built-in providers; the configuration entry
        name for custom providers.
        """
        return self._name

    @property
    def url(self) -> str:
        """Web URL of the repository, ``BASE_URL/OWNER/REPO``."""
        return f"{self._base_url}/{self._owner}/{self._repo}"

    def _repo_path(self) -> tuple[str, str]:
        if not self._owner or not self._repo:
            raise ValueError("Remote requires both owner and repo")
        return self._owner, self._repo

    def _session(self) -> requests.Session:
        """Return the HTTP session shared by every remote of this provider instance."""
        if not self._name:
            raise ValueError("Remote requires a provider")
        return get_provider_session(self._name)

    def track_commit(self, *commit_ids: str) -> list[CommitInfo]:
        """Return one :class:`CommitInfo` per commit ID (full or abbreviated SHA), in order.

        :raises ValueError: when no ID or an empty ID is given.
        :raises requests.HTTPError: when the provider rejects a request (unknown commit, private repo).
        """
        raise NotImplementedError

    def list_commits(self) -> list[CommitInfo]:
        """Return the first page of the default branch's commits, newest first."""
        raise NotImplementedError

    def list_tags(self) -> list[TagInfo]:
        """Return the repository tags in the order the provider lists them (first page)."""
        raise NotImplementedError

    def get_latest_tag(self) -> TagInfo:
        """Return the first tag :meth:`list_tags` reports.

        :raises ValueError: when the repository has no tags.
        """
        raise NotImplementedError

    def get_tag(self, tag: str | None) -> TagInfo:
        """Return the tag named exactly ``tag`` (``v1.2.0`` is not ``1.2.0``); ``None`` is the latest tag.

        :raises requests.HTTPError: 404 when no tag has that exact name.
        """
        if tag is None:
            return self.get_latest_tag()
        raise NotImplementedError

    def list_releases(self) -> list[ReleaseInfo]:
        """Return the releases in the order the provider lists them, newest first (first page)."""
        raise NotImplementedError

    def get_latest_release(self, prerelease: bool = False) -> ReleaseInfo:
        """Return the newest stable release, or with ``prerelease=True`` the newest including pre-releases."""
        raise NotImplementedError

    def get_release(self, tag: str) -> ReleaseInfo:
        """Return the release of the exact tag ``tag``.

        :raises ValueError: for an empty tag.
        :raises requests.HTTPError: 404 when no release has that exact tag.
        """
        raise NotImplementedError


_LOGGED_TOKEN_SOURCES: set[tuple[str, str]] = set()
"""``(instance, source)`` pairs already logged at debug level in this process."""


class InstanceToken(AuthBase):
    """Bearer token sent only to the hosts of one provider instance.

    Passed per request, never stored on a session. requests drops ``Authorization`` when
    a redirect leaves the host and does not call the auth object again, so redirects to
    download hosts carry no token.
    """

    def __init__(self, token: str, hosts: frozenset[str]) -> None:
        self.token = token
        self.hosts = hosts

    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        if (urlsplit(request.url or "").hostname or "").lower() in self.hosts:
            request.headers["Authorization"] = f"Bearer {self.token}"
        return request


class ReleaseRemote(Remote):
    """A repository on a provider instance whose release API gitnest implements.

    Holds the provider-neutral behavior (asset resolution and selection, downloads into
    ``APP_DIR``, reuse, partial-file cleanup, credentials). Subclasses implement the API
    queries (:meth:`list_releases`, :meth:`get_release`, :meth:`get_latest_release`,
    tags, commits), :meth:`_source_archive_url` and :meth:`_source_archive_request`,
    :meth:`_asset_request`, :meth:`_parse_url_tail`, and :meth:`explain_http_error`.
    """

    API_ACCEPT: ClassVar[str | None] = None
    """``Accept`` header of API requests."""
    SOURCE_ARCHIVE_EXTENSIONS: ClassVar[frozenset[str]] = frozenset(ARCHIVE_EXTENSIONS)
    """Archive kinds the provider serves as source archives; they are the fallback for ``ext``."""

    def __init__(self, *, info: ProviderInfo, owner: str | None = None, repo: str | None = None) -> None:
        super().__init__(base_url=info.base_url, provider=info.type, owner=owner, repo=repo, name=info.name)
        self.info = info

    @property
    def api_url(self) -> str:
        """Root URL of the instance's API, without a trailing ``/``."""
        if self.info.api_url is None:
            raise ValueError(f"Provider {self.name} has no API URL")
        return self.info.api_url

    def _hosts(self) -> frozenset[str]:
        urls = (self.info.base_url, self.info.api_url)
        return frozenset((urlsplit(url).hostname or "").lower() for url in urls if url)

    def _auth(self) -> InstanceToken | None:
        found = token_for(self.info)
        if found is None:
            return None
        token, source = found
        if (self.info.name, source) not in _LOGGED_TOKEN_SOURCES:
            _LOGGED_TOKEN_SOURCES.add((self.info.name, source))
            log.debug("Using %s token from %s", self.info.name, source)
        return InstanceToken(token, self._hosts())

    def _request(
        self, url: str, *, headers: Mapping[str, str] | None = None, stream: bool = False, timeout: float = 10
    ) -> requests.Response:
        return self._session().get(url, headers=dict(headers or {}), auth=self._auth(), stream=stream, timeout=timeout)

    def _get(self, url: str, **kwargs: Any) -> requests.Response:
        timeout = kwargs.pop("timeout", 10)
        headers = {"Accept": self.API_ACCEPT} if self.API_ACCEPT else {}
        log.debug("GET %s", url)
        with ui.spinner(f"Querying {urlsplit(url).netloc}"):
            response = self._request(url, headers=headers, timeout=timeout)
        response.raise_for_status()
        return response

    @classmethod
    def explain_http_error(cls, response: requests.Response, info: ProviderInfo, message: str) -> str | None:
        """Return the CLI explanation of an HTTP error from instance ``info``, or ``None``."""
        return None

    def _source_archive_url(self, release: ReleaseInfo, ext: str) -> str:
        """Return the browser URL of the source archive of ``release``; its name is the saved file name.

        :raises ValueError: when ``ext`` is not in :attr:`SOURCE_ARCHIVE_EXTENSIONS`.
        """
        raise NotImplementedError

    def _source_archive_request(self, release: ReleaseInfo, ext: str) -> tuple[str, Mapping[str, str]]:
        """Return the URL and headers that fetch the source archive of ``release``."""
        raise NotImplementedError

    def _asset_request(self, asset: AssetInfo) -> tuple[str, Mapping[str, str]]:
        """Return the URL and headers that fetch ``asset``."""
        raise NotImplementedError

    @classmethod
    def _archive_ext(cls, ext: str) -> str:
        """Return the source archive kind for ``ext`` (``.tgz`` is ``.tar.gz``), or raise ``ValueError``."""
        archive_ext = ".tar.gz" if ext == ".tgz" else ext
        if archive_ext not in cls.SOURCE_ARCHIVE_EXTENSIONS:
            raise ValueError(f"No release asset matches extension: {ext}")
        return archive_ext

    def _no_release_error(self, *, only_prereleases: bool = False) -> ValueError:
        owner, repo = self._repo_path()
        example = format_target(self.name or GITHUB, owner, repo, "TAG")
        if only_prereleases:
            return ValueError(
                f"Repository {owner}/{repo} has only pre-releases. Pass --pre to include them, "
                f"or use a release target with a tag, such as {example}"
            )
        return ValueError(
            f"Repository {owner}/{repo} has no published releases (or does not exist). "
            f"Use a release target with a tag, such as {example}"
        )

    def _has_prereleases(self) -> bool:
        try:
            return any(release.classification != RELEASE_DRAFT for release in self.list_releases())
        except requests.HTTPError:
            return False

    @staticmethod
    def _filename_from_url(url: str) -> str:
        filename = Path(unquote(urlsplit(url).path)).name
        if not filename:
            raise ValueError(f"Could not determine filename from URL: {url}")
        return filename

    def _download_to_app_dir(
        self,
        *,
        source_url: str,
        fetch_url: str,
        fetch_headers: Mapping[str, str],
        filename: str,
        release: ReleaseInfo,
        asset: AssetInfo | None,
        source: str,
        reuse: bool = False,
        selection: SelectionInputs | None = None,
        expected: ExpectedDigest | None = None,
    ) -> DownloadInfo:
        owner, repo = self._repo_path()
        destination = release_dir(config_app_dir(CONF), self.name or GITHUB, owner, repo, release.tag_name)
        path = destination / path_segment(filename, "filename")
        reused = False
        if path.exists():
            if not reuse:
                raise FileExistsError(
                    f"Download destination already exists: {path}. Install it with gitnest install {path}, "
                    "or remove it to download again."
                )
            size = path.stat().st_size
            if asset is not None and asset.size and size != asset.size:
                raise FileExistsError(
                    f"Existing download does not match the release asset size ({size} != {asset.size} bytes): "
                    f"{path}. Remove it and retry."
                )
            actual = self._verify_reused(path, expected)
            reused = True
        else:
            destination.mkdir(parents=True, exist_ok=True)
            actual = self._stream_to(
                fetch_url, path, size=asset.size if asset is not None else None, headers=fetch_headers, expected=expected
            )
        if reused:
            log.log(ui.SUCCESS, "Reusing downloaded %s at %s", filename, path)
        else:
            log.log(ui.SUCCESS, "Downloaded %s to %s", filename, path)
        verification = Verification.checked(actual, expected)
        log_verification(filename, verification)
        return DownloadInfo(
            path=path,
            source_url=source_url,
            filename=filename,
            tag_name=release.tag_name,
            source=source,
            size=path.stat().st_size,
            release=release,
            asset=asset,
            reused=reused,
            selection=selection,
            verification=verification,
        )

    def _verify_reused(self, path: Path, expected: ExpectedDigest | None) -> str:
        """Hash a reused download and return its digest; on a mismatch remove it only when it is an unused cache entry.

        A file inside the directory of an installed version (active or inactive) is never removed,
        and neither is a file that changed while it was hashed or whose ownership cannot be told
        (unreadable install records); the error notes say what was kept and why.

        :raises DigestMismatchError: when the file does not match ``expected``.
        """
        before = path.stat()
        with ui.spinner(f"Verifying {path.name}"):
            actual = file_sha256(path)
        if expected is None or actual == expected.sha256:
            return actual
        error = DigestMismatchError(path.name, expected, actual)
        reason = _protected_reason(path)
        if reason is None and not _same_file(before, path):
            reason = "it changed while it was verified"
        if reason is None:
            path.unlink(missing_ok=True)
            error.add_note(f"Removed the cached download {path}; a rerun downloads it again.")
        else:
            error.add_note(f"Kept {path}: {reason}.")
        raise error

    def _stream_to(
        self,
        url: str,
        path: Path,
        *,
        size: int | None,
        headers: Mapping[str, str] | None = None,
        expected: ExpectedDigest | None = None,
    ) -> str:
        """Download ``url`` to ``path`` with a progress bar and return the file's SHA-256 digest.

        Chunks go to a temporary file of this attempt only (``FILENAME.RANDOM.part``, created
        exclusively next to ``path``) and are hashed as they are written. The file appears at
        ``path`` only after it matched ``expected`` (when given), through a hard link that never
        replaces an existing file. The temporary file is removed on every exit, including
        :class:`gitnest.ui.Cancelled` when a reporter cancels the download.

        :raises DigestMismatchError: when the downloaded bytes do not match ``expected``.
        :raises FileExistsError: when another download created ``path`` first; that file is kept.
        :raises OSError: when the file system of ``APP_DIR`` has no hard links.
        """
        log.debug("GET %s", url)
        partial, descriptor = _exclusive_partial(path)
        digest = hashlib.sha256()
        try:
            with os.fdopen(descriptor, "wb") as file, self._request(url, headers=headers, stream=True) as response:
                response.raise_for_status()
                length = response.headers.get("Content-Length")
                total = int(length) if length and length.isdigit() else size or None
                with ui.progress_bytes(path.name, total, cancellable=True) as advance:
                    for chunk in response.iter_content(DOWNLOAD_CHUNK_SIZE):
                        file.write(chunk)
                        digest.update(chunk)
                        advance(len(chunk))
            actual = digest.hexdigest()
            if expected is not None and actual != expected.sha256:
                raise DigestMismatchError(path.name, expected, actual)
            _publish(partial, path)
        finally:
            partial.unlink(missing_ok=True)
        log.debug("Wrote %s", path)
        return actual

    def _read_checksum_file(self, asset: AssetInfo) -> str:
        """Return the text of checksum file ``asset``, read into memory (never saved).

        It is requested like any asset (same credentials rules) and read up to
        :data:`~gitnest.digests.CHECKSUM_FILE_MAX_BYTES` decoded bytes.

        :raises requests.RequestException: for HTTP, connection, and timeout errors, with a note
            naming the checksum file.
        :raises ChecksumFileError: when it is larger than the limit or not UTF-8 text.
        """
        url, headers = self._asset_request(asset)
        log.debug("GET %s", url)
        data = bytearray()
        try:
            with ui.spinner(f"Reading {asset.name}"), self._request(url, headers=headers, stream=True) as response:
                response.raise_for_status()
                for chunk in response.iter_content(CHECKSUM_READ_CHUNK):
                    data.extend(chunk)
                    if len(data) > CHECKSUM_FILE_MAX_BYTES:
                        raise ChecksumFileError(
                            f"Checksum file {asset.name} is larger than {CHECKSUM_FILE_MAX_BYTES // 1024 // 1024} MiB, "
                            "so gitnest does not read it. Pass --sha256 with the digest you trust."
                        )
        except requests.RequestException as exc:
            exc.add_note(
                f"Could not read the checksum file {asset.name} of this release. Retry later, or pass --sha256 "
                "with the digest you trust."
            )
            raise
        try:
            return bytes(data).decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ChecksumFileError(
                f"Checksum file {asset.name} is not UTF-8 text. Pass --sha256 with the digest you trust."
            ) from exc

    def _checksum_digest(self, release: ReleaseInfo, target: AssetInfo) -> ExpectedDigest | None:
        """Return the digest the release's checksum files list for ``target``, or ``None``.

        Per-asset files come first; release-wide files are read only when no per-asset file
        lists ``target``. Every file of the consulted group is read before a digest is accepted.

        :raises DigestConflictError: when the files of one group list different digests.
        :raises ChecksumFileError: when the files to read exceed the per-resolution budget, or one
            cannot be used.
        """
        by_name = {item.name: item for item in release.assets}
        per_asset_names = per_asset_checksum_names(target.name)
        per_asset = [by_name[name] for name in per_asset_names if name in by_name]
        release_wide = [
            item
            for item in release.assets
            if item.name != target.name and item.name not in per_asset_names and is_release_checksum_name(item.name)
        ]
        read = 0
        for group, is_per_asset in ((per_asset, True), (release_wide, False)):
            if not group:
                continue
            if read + len(group) > CHECKSUM_FILES_PER_RESOLUTION:
                names = ", ".join(item.name for item in group)
                raise ChecksumFileError(
                    f"Verifying {target.name} would read {read + len(group)} checksum files ({names}), more than the "
                    f"{CHECKSUM_FILES_PER_RESOLUTION} gitnest reads for one file. Pass --sha256 with the digest you trust."
                )
            read += len(group)
            entries = [
                (item.name, digest)
                for item in group
                for digest in checksum_entries(self._read_checksum_file(item), target.name, per_asset=is_per_asset)
            ]
            found = single_digest(target.name, entries)
            if found is not None:
                return ExpectedDigest(found[1], SOURCE_CHECKSUM_FILE, found[0])
        return None

    def expected_digest(
        self, resolution: AssetResolution, asset: AssetInfo | None = None, *, sha256: str | None = None
    ) -> ExpectedDigest | None:
        """Return the SHA-256 digest a download of ``resolution`` must match, or ``None`` when it would be unverified.

        Sources, first available wins: ``sha256`` (``--sha256``; a warning notes when the forge
        publishes another digest), the forge digest of the asset (:attr:`AssetInfo.digest`), the
        per-asset checksum files ``ASSET.sha256`` and ``ASSET.sha256sum``, then the release-wide
        checksum files (see :func:`gitnest.digests.is_release_checksum_name`). Checksum files are
        read into memory, at most :data:`~gitnest.digests.CHECKSUM_FILES_PER_RESOLUTION` files of
        up to 1 MiB. Source archives have only ``sha256``.

        :param asset: the asset to verify; ``None`` uses the resolution's selected asset (none for
            source archives and unresolved ties).
        :param sha256: a digest the caller trusts (:func:`gitnest.digests.parse_sha256` format).
        :raises ValueError: for a malformed ``sha256``.
        :raises DigestConflictError: when checksum files disagree.
        :raises ChecksumFileError: when a checksum file is too large or not UTF-8, or too many apply.
        :raises requests.RequestException: when a checksum file cannot be fetched, also without
            required verification.
        """
        user = parse_sha256(sha256) if sha256 is not None else None
        target = asset if asset is not None else resolution.selected_asset
        if user is not None:
            if target is not None and target.digest is not None and target.digest != user:
                log.warning(
                    "The forge publishes another digest for %s (%s); verifying against --sha256 %s.",
                    target.name,
                    target.digest,
                    user,
                )
            return ExpectedDigest(user, SOURCE_USER)
        if target is None:
            return None
        if target.digest is not None:
            return ExpectedDigest(target.digest, SOURCE_FORGE)
        return self._checksum_digest(resolution.release, target)

    def plan_digest(
        self,
        resolution: AssetResolution,
        asset: AssetInfo | None = None,
        *,
        sha256: str | None = None,
        require_digest: bool | None = None,
    ) -> AssetResolution:
        """Return ``resolution`` with :attr:`AssetResolution.digest` set, as dry runs report it.

        Reads checksum files into memory like :meth:`expected_digest`, never the file itself.
        ``asset`` picks one of tied candidates; without it, ties and no-match results are
        returned unchanged (no single file to verify). ``require_digest`` ``None`` reads
        ``REQUIRE_DIGEST``.
        """
        required = config_require_digest(CONF) if require_digest is None else require_digest
        if asset is None and resolution.selected_asset is None and resolution.source_url is None:
            return resolution
        expected = self.expected_digest(resolution, asset, sha256=sha256)
        return replace(resolution, digest=DigestPlan(expected, required))

    def _release_for(self, tag: str | None, prerelease: bool = False) -> ReleaseInfo:
        """Return release ``tag``, else the latest release of the channel (see :meth:`get_latest_release`).

        GitHub's ``/releases/latest`` answers 404 both without releases and when every release is
        a pre-release, so a 404 costs one release listing to tell the two apart in the message.
        """
        if tag is not None:
            return self.get_release(tag)
        try:
            return self.get_latest_release(prerelease=prerelease)
        except NoReleaseError as exc:
            raise self._no_release_error(only_prereleases=exc.only_prereleases) from exc
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code != 404:
                raise
            only = not prerelease and self._has_prereleases()
            raise self._no_release_error(only_prereleases=only) from exc

    def resolve_asset(
        self,
        tag: str | None = None,
        ext: str | None = None,
        *,
        platform: Platform | None = None,
        filters: Sequence[str] = (),
        filename: str | None = None,
        source_archive: bool = False,
        release: ReleaseInfo | None = None,
        preferences: AssetPreferences | None = None,
        install_packages: bool = False,
        pattern: str | None = None,
        prerelease: bool = False,
    ) -> AssetResolution:
        """Resolve what :meth:`download_asset` would fetch, without downloading.

        See :meth:`download_asset` for the parameters.
        """
        channel = CHANNEL_PRERELEASE if prerelease else CHANNEL_STABLE
        normalized_ext = normalize_ext(ext) if ext else None
        asset_pattern = normalize_pattern(pattern)
        if filename is not None and (normalized_ext or filters or platform or source_archive or asset_pattern):
            raise ValueError("An exact asset filename cannot be combined with ext, platform, pattern, or asset filters")
        if source_archive and asset_pattern is not None:
            raise ValueError("A source archive download cannot be combined with an asset-name pattern")
        resolved_release = release or self._release_for(tag, prerelease)

        if filename is not None:
            for item in resolved_release.assets:
                if item.name == filename:
                    return AssetResolution(release=resolved_release, inputs=SelectionInputs(channel=channel), asset=item)
            raise ValueError(f"Release {resolved_release.tag_name} has no asset named {filename}")

        if source_archive:
            if normalized_ext is None:
                raise ValueError("A source archive download requires an extension")
            return AssetResolution(
                release=resolved_release,
                inputs=SelectionInputs(ext=normalized_ext, channel=channel),
                source_url=self._source_archive_url(resolved_release, normalized_ext),
            )

        target = platform or resolve_platform()
        is_host = is_host_platform(target)
        selection = select_assets(
            resolved_release.assets,
            target,
            ext=normalized_ext,
            filters=filters,
            # The running Python can only judge wheels for this machine.
            check_interpreter=is_host,
            preferences=preferences if preferences is not None else load_preferences(target.os, CONF),
            package_kinds=host_package_kinds() if is_host or install_packages else None,
            check_explicit_packages=install_packages,
            pattern=asset_pattern,
        )
        inputs = SelectionInputs(
            os=target.os,
            arch=target.arch,
            libc=target.libc,
            ext=normalized_ext,
            filters=selection.filters,
            pattern=asset_pattern,
            channel=channel,
        )
        source_url: str | None = None
        archive_ext = ".tar.gz" if normalized_ext == ".tgz" else normalized_ext
        if (
            normalized_ext is not None
            and asset_pattern is None
            and not selection.kind_matched
            and archive_ext in self.SOURCE_ARCHIVE_EXTENSIONS
        ):
            source_url = self._source_archive_url(resolved_release, normalized_ext)
        return AssetResolution(release=resolved_release, inputs=inputs, selection=selection, source_url=source_url)

    def download_asset(
        self,
        tag: str | None = None,
        ext: str | None = None,
        *,
        platform: Platform | None = None,
        filters: Sequence[str] = (),
        filename: str | None = None,
        source_archive: bool = False,
        choose: Callable[[Sequence[AssetInfo]], AssetInfo] | None = None,
        reuse: bool = False,
        release: ReleaseInfo | None = None,
        preferences: AssetPreferences | None = None,
        install_packages: bool = False,
        pattern: str | None = None,
        prerelease: bool = False,
        sha256: str | None = None,
        require_digest: bool | None = None,
    ) -> DownloadInfo:
        """Download a release asset or source archive into ``APP_DIR/provider/owner/repo/tag/filename``.

        The file is verified against the expected SHA-256 digest (see :meth:`expected_digest`),
        which is resolved after selection and before anything is downloaded. A new download
        appears under its final name only once it matched; a reused file is hashed again and, on
        a mismatch, removed only when no installed version uses its directory. Without an
        expected digest the file is unverified. :attr:`DownloadInfo.verification` reports the
        outcome.

        :param tag: exact release tag; ``None`` uses the latest release.
        :param ext: asset kind such as ``.tar.gz``, ``.zip``, or ``.whl``; narrows selection.
        :param platform: target platform; ``None`` detects the host.
        :param filters: ``--asset-name`` substrings; a ``^`` prefix excludes.
        :param filename: exact asset name; skips platform selection.
        :param source_archive: download the repository source archive for ``ext``.
        :param choose: callback that picks one asset when several fit; ties raise without it.
        :param reuse: keep an existing destination file whose size matches the asset.
        :param release: already fetched release to use instead of looking it up.
        :param preferences: asset preferences for platform selection; ``None`` loads the
            configured ``assets.<os>`` preferences for the target OS. Ignored for exact
            filenames and source archives.
        :param install_packages: the download is for an install on this machine, so an
            explicit ``.deb``/``.rpm`` ``ext`` must be supported by this machine's Linux
            family. Preferred ``.deb``/``.rpm`` entries are always checked when the
            target is this machine.
        :param pattern: asset-name pattern (``*``, ``?``, ``[...]``; whole name, any case)
            applied before platform selection. A literal known extension at its end sets
            ``ext``. A pattern never falls back to the source archive and cannot be
            combined with ``filename`` or ``source_archive``.
        :param prerelease: without ``tag``, include pre-releases when choosing the latest
            release (the ``prerelease`` channel); explicit tags ignore it.
        :param sha256: digest the file must have (``--sha256``); it replaces the forge digest
            and checksum files. Validated before any request.
        :param require_digest: fail when no expected digest exists; ``None`` reads ``REQUIRE_DIGEST``.
        :raises ValueError: for a malformed ``sha256`` or an invalid ``REQUIRE_DIGEST``.
        :raises DigestRequiredError: when verification is required and no digest exists; nothing is downloaded.
        :raises DigestConflictError: when checksum files disagree; nothing is downloaded.
        :raises DigestMismatchError: when the file does not match; a reused file that no installed version uses is removed.
        """
        user = parse_sha256(sha256) if sha256 is not None else None
        required = config_require_digest(CONF) if require_digest is None else require_digest
        resolution = self.resolve_asset(
            tag,
            ext,
            platform=platform,
            filters=filters,
            filename=filename,
            source_archive=source_archive,
            release=release,
            preferences=preferences,
            install_packages=install_packages,
            pattern=pattern,
            prerelease=prerelease,
        )
        if resolution.asset is None and resolution.source_url is not None:
            if resolution.inputs.ext is None:
                raise RuntimeError("Source archive resolution has no extension")
            archive_name = self._filename_from_url(resolution.source_url)
            archive_digest = ExpectedDigest(user, SOURCE_USER) if user is not None else None
            if required and archive_digest is None:
                raise DigestRequiredError(archive_name, "source archives have no published digest")
            fetch_url, fetch_headers = self._source_archive_request(resolution.release, resolution.inputs.ext)
            return self._download_to_app_dir(
                source_url=resolution.source_url,
                fetch_url=fetch_url,
                fetch_headers=fetch_headers,
                filename=archive_name,
                release=resolution.release,
                asset=None,
                source=DOWNLOAD_SOURCE_ARCHIVE,
                reuse=reuse,
                selection=resolution.inputs,
                expected=archive_digest,
            )

        if resolution.asset is not None:
            asset = resolution.asset
        elif resolution.selection is not None:
            asset = pick_asset(resolution.selection, choose=choose)
            inputs = resolution.inputs
            if inputs.os and inputs.arch:
                target = Platform(os=inputs.os, arch=inputs.arch, libc=inputs.libc)
                log.info("Selected %s for %s", asset.name, target)
        else:
            raise RuntimeError("Asset resolution produced no outcome")
        expected = self.expected_digest(resolution, asset, sha256=user)
        if required and expected is None:
            raise DigestRequiredError(asset.name)
        fetch_url, fetch_headers = self._asset_request(asset)
        return self._download_to_app_dir(
            source_url=asset.download_url,
            fetch_url=fetch_url,
            fetch_headers=fetch_headers,
            filename=asset.name,
            release=resolution.release,
            asset=asset,
            source=DOWNLOAD_SOURCE_ASSET,
            reuse=reuse,
            selection=resolution.inputs,
            expected=expected,
        )


class Github(ReleaseRemote):
    """A repository on github.com or on a GitHub Enterprise instance (custom ``provider: github``).

    API requests go to ``api_url`` (``https://api.github.com``, or ``URL/api/v3`` for
    Enterprise). Assets and source archives download through the API, so private
    repositories work with a token; :attr:`DownloadInfo.source_url` keeps the browser URL.
    """

    API_ACCEPT = "application/vnd.github+json"

    def __init__(self, *, owner: str | None = None, repo: str | None = None, info: ProviderInfo | None = None) -> None:
        super().__init__(info=info or _builtin_info(GITHUB), owner=owner, repo=repo)

    @classmethod
    def _parse_url_tail(cls, remote: Remote, repo_tail: list[str]) -> RemoteURLTarget:
        """Read GitHub URL paths: commits, tags, releases, assets, and source archives."""
        if not repo_tail:
            return RemoteURLTarget(remote=remote, kind="repo")

        if repo_tail[0] == "commit" and len(repo_tail) >= 2 and repo_tail[1]:
            return RemoteURLTarget(remote=remote, kind="commit", commit_id=repo_tail[1])

        if repo_tail[0] == "tree" and len(repo_tail) >= 2 and repo_tail[1]:
            return RemoteURLTarget(remote=remote, kind="tag", tag="/".join(repo_tail[1:]))

        if repo_tail[0:2] == ["releases", "latest"]:
            return RemoteURLTarget(remote=remote, kind="release", latest=True)

        if repo_tail[0:2] == ["releases", "tag"] and len(repo_tail) >= 3:
            return RemoteURLTarget(remote=remote, kind="release", tag="/".join(repo_tail[2:]))

        if repo_tail[0:2] == ["releases", "download"] and len(repo_tail) >= 4:
            tag = repo_tail[2]
            filename = repo_tail[-1]
            return RemoteURLTarget(
                remote=remote,
                kind="asset",
                tag=tag,
                filename=filename,
                ext=Remote._ext_from_filename(filename),
            )

        if repo_tail[0:3] == ["archive", "refs", "tags"] and len(repo_tail) >= 4:
            archive = Remote._split_archive_tag(repo_tail[3:])
            if archive is not None:
                tag, ext = archive
                return RemoteURLTarget(remote=remote, kind="archive", tag=tag, ext=ext)

        return RemoteURLTarget(remote=remote, kind="repo")

    @classmethod
    def explain_http_error(cls, response: requests.Response, info: ProviderInfo, message: str) -> str | None:
        status = response.status_code
        if status in {403, 429} and response.headers.get("X-RateLimit-Remaining") == "0":
            return f"{info.name} API rate limit exceeded ({message}). Set {_token_hint(info)} to raise the limit."
        if status == 401:
            return _rejected_token(info, message)
        if status == 404:
            return (
                f"Not found on {info.name}: {response.url or message}. Check the owner, repository, tag, or commit; "
                f"tags match exactly (v1.2.0 is not 1.2.0), and gitnest tag list {info.name}/OWNER/REPO shows the "
                f"existing ones. Private repositories also need {info.token_key}."
            )
        return None

    @staticmethod
    def _commit_info(commit: Mapping[str, Any]) -> CommitInfo:
        details = commit["commit"]
        author = details["author"]
        return CommitInfo(
            sha=str(commit["sha"]),
            message=str(details["message"]),
            date=str(author["date"]),
        )

    @staticmethod
    def _tag_info(tag: Mapping[str, Any]) -> TagInfo:
        commit = tag["commit"]
        return TagInfo(
            name=str(tag["name"]),
            sha=str(commit["sha"]),
            url=str(commit["url"]),
            raw=tag,
        )

    @staticmethod
    def _tag_info_from_ref(tag: str, ref: Mapping[str, Any]) -> TagInfo:
        ref_object = ref["object"]
        return TagInfo(
            name=tag,
            sha=str(ref_object["sha"]),
            url=str(ref_object["url"]),
            raw=ref,
        )

    @staticmethod
    def _asset_info(asset: Mapping[str, Any]) -> AssetInfo:
        return AssetInfo(
            id=int(asset["id"]),
            name=str(asset["name"]),
            size=int(asset["size"]),
            download_url=str(asset["browser_download_url"]),
            content_type=str(asset["content_type"]) if asset.get("content_type") is not None else None,
            created_at=str(asset["created_at"]) if asset.get("created_at") is not None else None,
            updated_at=str(asset["updated_at"]) if asset.get("updated_at") is not None else None,
            raw=asset,
            digest=_forge_sha256(asset.get("digest")),
        )

    @classmethod
    def _release_info(cls, release: Mapping[str, Any]) -> ReleaseInfo:
        if release.get("draft"):
            classification = RELEASE_DRAFT
        elif release.get("prerelease"):
            classification = RELEASE_PRERELEASE
        else:
            classification = RELEASE_STABLE

        return ReleaseInfo(
            id=int(release["id"]),
            tag_name=str(release["tag_name"]),
            name=str(release["name"]) if release.get("name") is not None else None,
            url=str(release.get("html_url") or release["url"]),
            created_at=str(release["created_at"]) if release.get("created_at") is not None else None,
            published_at=str(release["published_at"]) if release.get("published_at") is not None else None,
            classification=classification,
            assets=tuple(cls._asset_info(asset) for asset in release.get("assets", ())),
            raw=release,
        )

    def _repo_api(self) -> str:
        owner, repo = self._repo_path()
        return f"{self.api_url}/repos/{owner}/{repo}"

    def _source_archive_url(self, release: ReleaseInfo, ext: str) -> str:
        owner, repo = self._repo_path()
        archive_ext = self._archive_ext(ext)
        return f"{self._base_url}/{owner}/{repo}/archive/refs/tags/{quote(release.tag_name, safe='')}{archive_ext}"

    def _source_archive_request(self, release: ReleaseInfo, ext: str) -> tuple[str, Mapping[str, str]]:
        kind = "zipball" if self._archive_ext(ext) == ".zip" else "tarball"
        tag = quote(release.tag_name, safe="/")
        return f"{self._repo_api()}/{kind}/refs/tags/{tag}", {"Accept": self.API_ACCEPT or "*/*"}

    def _asset_request(self, asset: AssetInfo) -> tuple[str, Mapping[str, str]]:
        """Fetch through the API asset URL (raw ``url``), which takes the token, unlike ``browser_download_url``.

        ``Accept: application/octet-stream`` makes the API serve the file instead of its metadata.
        """
        return str(asset.raw["url"]), {"Accept": "application/octet-stream"}

    def track_commit(self, *commit_ids: str) -> list[CommitInfo]:
        if not commit_ids:
            raise ValueError("At least one commit ID is required")

        commits: list[CommitInfo] = []
        for commit_id in commit_ids:
            if not commit_id:
                raise ValueError("Commit ID cannot be empty")
            commits.append(self._commit_info(self._get(f"{self._repo_api()}/commits/{commit_id}").json()))

        return commits

    def list_commits(self) -> list[CommitInfo]:
        return [self._commit_info(commit) for commit in self._get(f"{self._repo_api()}/commits").json()]

    def list_tags(self) -> list[TagInfo]:
        return [self._tag_info(tag) for tag in self._get(f"{self._repo_api()}/tags").json()]

    def get_latest_tag(self) -> TagInfo:
        tags = self.list_tags()
        if not tags:
            raise ValueError("Repository has no tags")
        return tags[0]

    def get_tag(self, tag: str | None) -> TagInfo:
        if tag is None:
            return self.get_latest_tag()
        if not tag:
            raise ValueError("Tag cannot be empty")
        return self._tag_info_from_ref(tag, self._get(f"{self._repo_api()}/git/ref/tags/{tag}").json())

    def list_releases(self) -> list[ReleaseInfo]:
        return [self._release_info(release) for release in self._get(f"{self._repo_api()}/releases").json()]

    def get_latest_release(self, prerelease: bool = False) -> ReleaseInfo:
        """Return GitHub's latest release, or with ``prerelease=True`` the newest non-draft release.

        :raises NoReleaseError: with ``prerelease=True`` when the repository has no non-draft release.
        """
        if not prerelease:
            return self._release_info(self._get(f"{self._repo_api()}/releases/latest").json())
        for release in self.list_releases():
            if release.classification != RELEASE_DRAFT:
                return release
        raise NoReleaseError("Repository has no published releases")

    def get_release(self, tag: str) -> ReleaseInfo:
        if not tag:
            raise ValueError("Tag cannot be empty")
        return self._release_info(self._get(f"{self._repo_api()}/releases/tags/{tag}").json())


class Gitlab(ReleaseRemote):
    """A project on gitlab.com or on a self-managed GitLab instance (custom ``provider: gitlab``).

    Owners may be nested groups (``group/subgroup``). The API is ``api_url``
    (``https://gitlab.com/api/v4``, or ``URL/api/v4`` for custom instances). Release links
    become assets named after the file they deliver (see :meth:`_link_asset`); links with
    a direct asset path and source archives download through the API, so private
    projects work with a token.
    """

    SOURCE_ARCHIVE_EXTENSIONS = frozenset({".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar"})

    def __init__(self, *, owner: str | None = None, repo: str | None = None, info: ProviderInfo | None = None) -> None:
        super().__init__(info=info or _builtin_info(GITLAB), owner=owner, repo=repo)

    @classmethod
    def _split_url_path(cls, parts: list[str]) -> tuple[str, str, list[str]] | None:
        """Split at the first ``-`` part, as GitLab routes do; without it the whole path is the project."""
        if NESTED_SEPARATOR in parts:
            index = parts.index(NESTED_SEPARATOR)
            project, route = parts[:index], parts[index + 1 :]
        else:
            project, route = parts, []
        if len(project) < 2:
            return None
        return "/".join(project[:-1]), project[-1], route

    @classmethod
    def _parse_url_tail(cls, remote: Remote, repo_tail: list[str]) -> RemoteURLTarget:
        """Read GitLab routes after ``/-/``: releases, release downloads, tags, trees, archives, commits."""
        if not repo_tail:
            return RemoteURLTarget(remote=remote, kind="repo")
        head, rest = repo_tail[0], repo_tail[1:]
        if head == "releases":
            if not rest:
                return RemoteURLTarget(remote=remote, kind="release", latest=True)
            tag: str | None
            if rest[:2] == ["permalink", "latest"]:
                tag, route = None, rest[2:]
            else:
                tag, route = rest[0], rest[1:]
            if route[:1] == ["downloads"] and len(route) >= 2:
                filename = route[-1]
                return RemoteURLTarget(
                    remote=remote,
                    kind="asset",
                    tag=tag,
                    filename=filename,
                    ext=Remote._ext_from_filename(filename),
                    latest=tag is None,
                )
            return RemoteURLTarget(remote=remote, kind="release", tag=tag, latest=tag is None)
        if head in {"tags", "tree"} and rest:
            return RemoteURLTarget(remote=remote, kind="tag", tag="/".join(rest))
        if head == "commit" and rest and rest[0]:
            return RemoteURLTarget(remote=remote, kind="commit", commit_id=rest[0])
        if head == "archive" and len(rest) >= 2:
            ext = Remote._ext_from_filename(rest[-1])
            if ext is not None:
                return RemoteURLTarget(remote=remote, kind="archive", tag="/".join(rest[:-1]), ext=ext)
        return RemoteURLTarget(remote=remote, kind="repo")

    @classmethod
    def explain_http_error(cls, response: requests.Response, info: ProviderInfo, message: str) -> str | None:
        status = response.status_code
        exhausted = response.headers.get("RateLimit-Remaining") == "0"
        if status == 429 or (status == 403 and exhausted):
            return f"{info.name} API rate limit exceeded ({message}). Set {_token_hint(info)} to raise the limit."
        if status == 401:
            return _rejected_token(info, message)
        if status == 404:
            private = " or ".join((str(info.token_key), *info.token_env[:1]))
            return (
                f"Not found on {info.name}: {response.url or message}. Check the group, project, tag, or commit; "
                f"tags match exactly (v1.2.0 is not 1.2.0), and gitnest tag list {info.name}/GROUP/PROJECT shows the "
                f"existing ones. Private projects need {private}."
            )
        return None

    def _project_api(self) -> str:
        owner, repo = self._repo_path()
        return f"{self.api_url}/projects/{quote(f'{owner}/{repo}', safe='')}"

    @staticmethod
    def _direct_asset_path(link: Mapping[str, Any]) -> str | None:
        """Return the path after ``/-/releases/TAG/downloads/`` in the link's direct asset URL."""
        parts = _url_parts(str(link.get("direct_asset_url") or ""))
        for index in range(len(parts) - 4):
            if parts[index : index + 2] == [NESTED_SEPARATOR, "releases"] and parts[index + 3] == "downloads":
                return "/".join(parts[index + 4 :])
        return None

    @classmethod
    def _link_asset(cls, link: Mapping[str, Any], tag: str) -> AssetInfo:
        """Map a release link to an asset named after its file.

        The name is the last segment of the direct asset path, else the last URL segment
        when it has a file extension, else the link label.
        """
        label = str(link.get("name") or "")
        url = str(link["url"])
        direct_path = cls._direct_asset_path(link)
        url_parts = _url_parts(url)
        if direct_path:
            name = direct_path.rsplit("/", 1)[-1]
        elif url_parts and Path(url_parts[-1]).suffix:
            name = url_parts[-1]
        else:
            name = label
        return AssetInfo(
            id=int(link.get("id") or 0),
            name=name,
            size=None,
            download_url=str(link.get("direct_asset_url") or url),
            content_type=None,
            created_at=None,
            updated_at=None,
            raw={**link, "direct_asset_path": direct_path, "release_tag": tag},
            label=label if label and label != name else None,
        )

    def _release_info(self, release: Mapping[str, Any]) -> ReleaseInfo:
        tag = str(release["tag_name"])
        links = release.get("_links") or {}
        assets = release.get("assets") or {}
        return ReleaseInfo(
            id=None,
            tag_name=tag,
            name=str(release["name"]) if release.get("name") is not None else None,
            url=str(links.get("self") or f"{self.url}/-/releases/{quote(tag, safe='')}"),
            created_at=str(release["created_at"]) if release.get("created_at") is not None else None,
            published_at=str(release["released_at"]) if release.get("released_at") is not None else None,
            classification=self._classification(release, tag),
            assets=tuple(self._link_asset(link, tag) for link in assets.get("links") or ()),
            raw=release,
        )

    @staticmethod
    def _classification(release: Mapping[str, Any], tag: str) -> str:
        if release.get("upcoming_release"):
            return RELEASE_UPCOMING
        return RELEASE_PRERELEASE if is_prerelease_tag(tag) else RELEASE_STABLE

    def _tag_info(self, tag: Mapping[str, Any]) -> TagInfo:
        commit = tag.get("commit") or {}
        sha = str(commit.get("id") or tag.get("target") or "")
        return TagInfo(name=str(tag["name"]), sha=sha, url=str(commit.get("web_url") or f"{self.url}/-/commit/{sha}"), raw=tag)

    @staticmethod
    def _commit_info(commit: Mapping[str, Any]) -> CommitInfo:
        return CommitInfo(
            sha=str(commit["id"]),
            message=str(commit.get("message") or commit.get("title") or ""),
            date=str(commit.get("authored_date") or commit.get("committed_date") or ""),
        )

    def _asset_request(self, asset: AssetInfo) -> tuple[str, Mapping[str, str]]:
        direct_path = asset.raw.get("direct_asset_path")
        tag = asset.raw.get("release_tag")
        if direct_path and tag:
            path = quote(str(direct_path), safe="/")
            return f"{self._project_api()}/releases/{quote(str(tag), safe='')}/downloads/{path}", {}
        return str(asset.raw["url"]), {}

    def _source_archive_url(self, release: ReleaseInfo, ext: str) -> str:
        archive_format = self._archive_ext(ext)[1:]
        sources = (release.raw.get("assets") or {}).get("sources") or ()
        for source in sources:
            if isinstance(source, Mapping) and source.get("format") == archive_format and source.get("url"):
                return str(source["url"])
        _owner, repo = self._repo_path()
        tag = release.tag_name
        filename = f"{repo}-{tag.replace('/', '-')}.{archive_format}"
        return f"{self.url}/-/archive/{quote(tag, safe='')}/{quote(filename)}"

    def _source_archive_request(self, release: ReleaseInfo, ext: str) -> tuple[str, Mapping[str, str]]:
        archive_format = self._archive_ext(ext)[1:]
        return f"{self._project_api()}/repository/archive.{archive_format}?sha={quote(release.tag_name, safe='')}", {}

    def track_commit(self, *commit_ids: str) -> list[CommitInfo]:
        if not commit_ids:
            raise ValueError("At least one commit ID is required")
        commits: list[CommitInfo] = []
        for commit_id in commit_ids:
            if not commit_id:
                raise ValueError("Commit ID cannot be empty")
            url = f"{self._project_api()}/repository/commits/{quote(commit_id, safe='')}"
            commits.append(self._commit_info(self._get(url).json()))
        return commits

    def list_commits(self) -> list[CommitInfo]:
        return [self._commit_info(commit) for commit in self._get(f"{self._project_api()}/repository/commits").json()]

    def list_tags(self) -> list[TagInfo]:
        return [self._tag_info(tag) for tag in self._get(f"{self._project_api()}/repository/tags?per_page=100").json()]

    def get_latest_tag(self) -> TagInfo:
        tags = self.list_tags()
        if not tags:
            raise ValueError("Repository has no tags")
        return tags[0]

    def get_tag(self, tag: str | None) -> TagInfo:
        if tag is None:
            return self.get_latest_tag()
        if not tag:
            raise ValueError("Tag cannot be empty")
        return self._tag_info(self._get(f"{self._project_api()}/repository/tags/{quote(tag, safe='')}").json())

    def list_releases(self) -> list[ReleaseInfo]:
        return [self._release_info(release) for release in self._get(f"{self._project_api()}/releases?per_page=100").json()]

    def get_latest_release(self, prerelease: bool = False) -> ReleaseInfo:
        """Return the newest ``stable`` release, or with ``prerelease=True`` the release GitLab reports as latest.

        Stable excludes upcoming releases and tags with a pre-release suffix (:func:`is_prerelease_tag`).

        :raises NoReleaseError: when no stable release exists; ``only_prereleases`` if other releases do.
        """
        if prerelease:
            return self._release_info(self._get(f"{self._project_api()}/releases/permalink/latest").json())
        releases = self.list_releases()
        for release in releases:
            if release.classification == RELEASE_STABLE:
                return release
        raise NoReleaseError("Project has no stable releases", only_prereleases=bool(releases))

    def get_release(self, tag: str) -> ReleaseInfo:
        if not tag:
            raise ValueError("Tag cannot be empty")
        return self._release_info(self._get(f"{self._project_api()}/releases/{quote(tag, safe='')}").json())


_REMOTE_CLASSES: dict[str, type[ReleaseRemote]] = {GITHUB: Github, GITLAB: Gitlab}
"""Provider types whose release operations gitnest implements."""


def explain_http_error(error: requests.HTTPError) -> str | None:
    """Return the likely cause of ``error`` as explained by the provider instance that answered.

    The instance is the one serving the first URL of the request (before redirects),
    matched against web and API roots. A rejected token is attributed to its source (see
    :func:`token_for`), and rate-limit hints name the configuration key plus, for the
    built-in ``github`` and ``gitlab``, their first token variable. Returns ``None`` for
    hosts of no instance, unimplemented provider types, and errors without an explanation.
    """
    response = error.response
    if response is None:
        return None
    first_url = response.history[0].url if response.history else response.url
    try:
        match = provider_for_url(first_url or "", api=True)
    except ValueError:
        return None
    if match is None:
        return None
    info = match[0]
    remote_class = _REMOTE_CLASSES.get(info.type)
    if remote_class is None:
        return None
    return remote_class.explain_http_error(response, info, str(error) or type(error).__name__)
