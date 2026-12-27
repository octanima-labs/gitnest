"""The ``gitnest`` command line: argument parsing, questions, and output around :mod:`gitnest.utils`.

:func:`main` is the console script entry point and the CLI's exception boundary: command
errors become ``[!]`` messages and exit status 1, usage errors exit 2, Ctrl-C exits 130.
"""

from __future__ import annotations

import csv
import sys
from argparse import (
    SUPPRESS,
    ArgumentParser,
    ArgumentTypeError,
    Namespace,
    RawDescriptionHelpFormatter,
)
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, is_dataclass
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
import yaml
from rich.console import Console, Group
from rich.markup import escape
from rich.panel import Panel

from . import YAML_SCHEMA, ui
from .config import CONF
from .digests import DIGEST_FORMAT, parse_sha256
from .platforms import (
    SELECTION_HINT,
    Platform,
    is_windows_installer_name,
    resolve_platform,
)
from .remotes import (
    DIRECT,
    AssetInfo,
    AssetResolution,
    CommitInfo,
    DownloadInfo,
    ReleaseInfo,
    ReleaseRemote,
    Remote,
    TagInfo,
    explain_http_error,
    format_target,
    parse_from_target,
    require_release_support,
)
from .utils import (
    INSTALL_WINDOWS_INSTALLER,
    INSTALLER_HANDOFF_MESSAGE,
    AppListInfo,
    CleanInfo,
    DownloadInstallInfo,
    EnsurePathInfo,
    InstallInfo,
    LinkSpec,
    ListItemInfo,
    SwitchInfo,
    UninstallInfo,
    UpdateInfo,
    ask_launchers,
    check_install_options,
    clean_downloads,
    confirm_system_package,
    confirm_windows_installer,
    ensure_path,
    install,
    install_from_url,
    installed_versions,
    list_apps,
    plan_clean,
    resolve_install_url,
    switch,
    uninstall,
)

log = ui.cli_logger()


@dataclass(frozen=True)
class ConfigEditInfo:
    """Result of ``gitnest config``: the user file that was opened and the system files below it.

    It reports paths only: ``CONF.edit_file()`` does not tell whether the edit was saved or cancelled.
    """

    path: Path | None
    system_paths: tuple[Path, ...] = ()


def _model(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {key: _model(item) for key, item in asdict(value).items() if key != "raw"}
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, tuple | list):
        return [_model(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _model(item) for key, item in value.items() if key != "raw"}
    return value


def _print_yaml(value: Any) -> None:
    ui.out(yaml.safe_dump(_model(value), sort_keys=False).rstrip())


def _print_commits(commits: Sequence[CommitInfo], *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(commits)
        return
    for commit in commits:
        ui.out(str(commit))


def _print_tags(tags: Sequence[TagInfo], *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(tags)
        return
    for tag in tags:
        ui.out(f"{tag.name} {tag.sha}")


def _print_releases(releases: Sequence[ReleaseInfo], *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(releases)
        return
    for release in releases:
        ui.out(f"{release.tag_name} {release.classification} {release.name or ''}".rstrip())


def _print_download(download: DownloadInfo, *, yaml_output: bool) -> None:
    # The selection and the download are reported by the library when they happen.
    if yaml_output:
        _print_yaml(download)


def _download_summary(download: DownloadInfo) -> dict[str, Any]:
    return {
        "path": download.path,
        "filename": download.filename,
        "tag": download.tag_name,
        "source": download.source,
        "source_url": download.source_url,
        "size": download.size,
        "reused": download.reused,
        "selection": download.selection,
        "verification": download.verification,
    }


def _print_resolution(resolution: AssetResolution, *, yaml_output: bool) -> None:
    report = resolution.report()
    if yaml_output:
        _print_yaml(report)
        return
    platform = report["platform"]
    target = f" for {Platform(**platform)}" if platform is not None else ""
    ui.out(f"Release {report['release']}{target}")
    if report.get("channel"):
        ui.out(f"Channel: {report['channel']}")
    if report["pattern"]:
        ui.out(f"Pattern: {report['pattern']}")
    for item in report["assets"]:
        reason = f" ({item['reason']})" if item["reason"] else ""
        label = f" [{item['label']}]" if item.get("label") else ""
        ui.out(f"  {item['status']:<9}  {item['name']}{label}{reason}")
    if report["preference"]:
        ui.out(f"Decided by preference: {report['preference']}")
    if report["variant"]:
        ui.out(f"Tie broken by variant: {report['variant']}")
    if report["ignored_preferences"] and platform is not None:
        ui.out(f"Ignored on {platform['os']}: {', '.join(report['ignored_preferences'])}")
    for note in report["preference_notes"]:
        ui.out(f"Preference {note}")
    result = report["result"]
    if result == "selected":
        ui.out(f"Result: selected {report['selected']}")
    elif result == "exact":
        ui.out(f"Result: exact asset {report['selected']}")
    elif result == "source_archive":
        ui.out(f"Result: source archive {report['source_url']}")
    elif result == "ambiguous":
        ui.out(f"Result: ambiguous between {', '.join(report['candidates'])}. {SELECTION_HINT}")
    else:
        ui.out(f"Result: no matching asset. {SELECTION_HINT}")
    digest = report.get("digest")
    if digest is not None:
        ui.out(_digest_line(digest))


def _digest_line(digest: dict[str, Any]) -> str:
    """Return the dry-run line naming the digest a download would be verified against."""
    if digest["expected"] is not None:
        source = f"{digest['source']} {digest['checksum_file']}" if digest["checksum_file"] else digest["source"]
        return f"Digest: {digest['expected']} ({source})"
    if digest["blocked"]:
        return "Digest: none available; required verification would refuse the file (pass --sha256)"
    return "Digest: none available; the file would be unverified"


def _print_download_install(info: DownloadInstallInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        payload: dict[str, Any] = {"download": _download_summary(info.download)}
        if info.handoff is not None:
            payload["handoff"] = info.handoff
        elif info.update is not None:
            payload["update"] = info.update
        else:
            payload["install"] = info.install
        _print_yaml(payload)
        return
    # The selection and the download are reported by the library when they happen.
    if info.handoff is not None:
        if info.handoff.kind == INSTALL_WINDOWS_INSTALLER:
            log.warning("%s. Run in PowerShell:\n  %s", INSTALLER_HANDOFF_MESSAGE, info.handoff.command)
        else:
            log.warning("gitnest does not install system packages. Run:\n  %s", info.handoff.command)
    elif info.update is not None:
        _print_update(info.update, yaml_output=False)
    elif info.install is not None:
        _print_install(info.install, yaml_output=False)


def _prompt_asset(candidates: Sequence[AssetInfo]) -> AssetInfo:
    selection = ui.choose("Several release assets fit. Select one:", [candidate.name for candidate in candidates])
    try:
        selected = int(selection)
    except ValueError as exc:
        raise ValueError(f"Invalid asset selection: {selection}") from exc
    if selected < 1 or selected > len(candidates):
        raise ValueError(f"Asset selection out of range: {selected}")
    return candidates[selected - 1]


def _asset_chooser() -> Callable[[Sequence[AssetInfo]], AssetInfo] | None:
    return _prompt_asset if sys.stdin.isatty() else None


def _is_url(value: str) -> bool:
    return Remote.is_url(value)


def _looks_like_target(value: str) -> bool:
    """Return whether ``value`` is not a local path but parses as a release target."""
    if Path(value).expanduser().exists():
        return False
    try:
        Remote.parse_release_target(value)
    except ValueError:
        return False
    return True


def _selection_options(args: Namespace, *, include_dry_run: bool = False) -> list[str]:
    options = [
        ("--ext", args.ext),
        ("--os", args.os),
        ("--arch", args.arch),
        ("--asset-name", args.asset_name),
    ]
    if include_dry_run:
        options.append(("--dry-run", args.dry_run))
        options.append(("--pre", args.pre))
    return [name for name, value in options if value]


def _log_notes(notes: Sequence[str]) -> None:
    for note in notes:
        log.info("%s", note)


def _log_icon(icon_path: Path | None, icon_source: str | None) -> None:
    """Report the icon of the Linux shortcuts and where it came from; nothing without an icon."""
    if icon_path is not None:
        log.info("Icon %s (from %s)", icon_path, icon_source)


def _log_install_details(info: InstallInfo) -> None:
    """Report the launchers and shortcuts an install created, then its notes."""
    if len(info.link_paths) == len(info.executable_paths):
        for link, executable in zip(info.link_paths, info.executable_paths, strict=True):
            log.info("Launcher %s -> %s", link, executable)
    else:
        for link in info.link_paths:
            log.info("Launcher %s", link)
    for shortcut in info.shortcut_paths:
        log.info("Shortcut %s", shortcut)
    _log_icon(info.icon_path, info.icon_source)
    if info.source_removed:
        log.debug("Removed source %s", info.source_path)
    if info.exit_code is not None:
        log.debug("Process %s exited with code %s", info.process_id, info.exit_code)
    _log_notes(info.notes)


def _print_install(info: InstallInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    log.log(ui.SUCCESS, "Installed %s as %s into %s", info.source_path.name, info.kind, info.destination)
    _log_install_details(info)


def _print_update(info: UpdateInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    log.log(
        ui.SUCCESS,
        "Updated %s/%s/%s to %s as %s into %s",
        info.provider,
        info.owner,
        info.repo,
        info.new_tag,
        info.install.kind,
        info.install.destination,
    )
    if info.switch is not None:
        _log_switch_details(info.switch)
    _log_install_details(info.install)
    for removed in info.removed:
        log.info("Removed %s/%s/%s %s (id %s)", info.provider, info.owner, info.repo, removed.tag, removed.install_id)
        _log_notes(removed.notes)
    _log_notes(info.notes)


def _log_switch_details(info: SwitchInfo) -> None:
    """Report which version became active, its launchers and shortcuts, then the switch notes."""
    name = f"{info.provider}/{info.owner}/{info.repo}"
    if info.previous_tag is not None:
        log.info("%s %s is now active (was %s)", name, info.tag, info.previous_tag)
    else:
        log.info("%s %s is now active", name, info.tag)
    for link in info.link_paths:
        log.info("Launcher %s", link)
    for shortcut in info.shortcut_paths:
        log.info("Shortcut %s", shortcut)
    _log_icon(info.icon_path, info.icon_source)
    _log_notes(info.notes)


def _print_switch(info: SwitchInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    name = f"{info.provider}/{info.owner}/{info.repo}"
    if info.previous_tag is None and any(note.endswith("is already active.") for note in info.notes):
        log.info("%s %s is already active", name, info.tag)
        return
    if info.previous_tag is not None:
        log.log(ui.SUCCESS, "%s %s is now active (was %s)", name, info.tag, info.previous_tag)
    else:
        log.log(ui.SUCCESS, "%s %s is now active", name, info.tag)
    for link in info.link_paths:
        log.info("Launcher %s", link)
    for shortcut in info.shortcut_paths:
        log.info("Shortcut %s", shortcut)
    _log_icon(info.icon_path, info.icon_source)
    _log_notes(info.notes)


def _print_version(*, yaml_output: bool) -> None:
    """Print the gitnest version, or with ``yaml_output`` a mapping with the version and the YAML schema."""
    current = package_version("gitnest")
    if yaml_output:
        _print_yaml({"version": current, "yaml_schema": YAML_SCHEMA})
        return
    ui.out(f"gitnest {current}")


def _print_uninstall(info: UninstallInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    name = f"{info.provider}/{info.owner}/{info.repo}"
    for removed in info.removed:
        if removed.handoff is not None:
            log.warning("gitnest does not remove system packages. Run:\n  %s", removed.handoff.command)
            continue
        log.log(ui.SUCCESS, "Uninstalled %s %s (id %s)", name, removed.tag, removed.install_id)
        for path in removed.removed_paths:
            log.debug("Removed %s", path)
        if removed.pipx_exit_code is not None:
            log.debug("pipx uninstall exited with code %s", removed.pipx_exit_code)
        _log_notes(removed.notes)
    if info.promoted is not None:
        log.log(ui.SUCCESS, "%s %s is now active", name, info.promoted.tag)
        for link in info.promoted.link_paths:
            log.info("Launcher %s", link)
        _log_notes(info.promoted.notes)
    _log_notes(info.notes)


def _origin_label(origin: str) -> str:
    """Return the host of a URL origin, or the origin text itself."""
    return urlsplit(origin).netloc if Remote.is_url(origin) else origin


def _list_item_line(item: ListItemInfo) -> str:
    marker = "*" if item.installed else " "
    parts = [f"{marker} {escape(item.name)}", escape(item.kind)]
    if item.active:
        parts.append("[bold]active[/bold]")
    if item.install_id is not None:
        parts.append(f"id={escape(item.install_id)}")
    if item.missing:
        parts.append("missing")
    if item.verified is not None:
        parts.append("verified" if item.verified else "unverified")
    if item.verification is not None:
        verification = item.verification
        label = f"verified({verification.source})" if verification.verified else verification.status
        parts.append(f"digest={escape(label)}")
    if item.programs:
        programs = ", ".join(f"{p.name} {p.version}" if p.version else p.name for p in item.programs)
        parts.append(f"program={escape(programs)}")
    if item.origin is not None:
        parts.append(f"from={escape(_origin_label(item.origin))}")
    if item.content_counts:
        counts = " ".join(f"{escape(kind)}={count}" for kind, count in sorted(item.content_counts.items()))
        parts.append(counts)
    return "  ".join(parts)


def _print_app_list(info: AppListInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return

    console = Console()
    if not info.providers:
        message = "No installed apps found." if info.installed_only else "No apps found."
        console.print(Panel(message, title="gitnest"))
        return

    provider_panels = []
    for provider in info.providers:
        owner_panels = []
        for owner in provider.owners:
            repo_panels = []
            for repo in owner.repos:
                lines: list[str] = []
                for tag in repo.tags:
                    lines.append(f"[bold]{escape(tag.name)}[/bold]")
                    lines.extend(_list_item_line(item) for item in tag.items)
                repo_panels.append(Panel("\n".join(lines), title=escape(repo.name)))
            owner_panels.append(Panel(Group(*repo_panels), title=escape(owner.name)))
        provider_panels.append(Panel(Group(*owner_panels), title=escape(provider.name)))
    console.print(Group(*provider_panels))


def _clean_lines(info: CleanInfo) -> list[str]:
    total = sum(item.size for item in info.paths)
    lines = [f"  {ui.format_size(item.size):>10}  {item.path}" for item in info.paths]
    lines.append(f"  {ui.format_size(total):>10}  total, {len(info.paths)} path(s)")
    return lines


def _print_clean(info: CleanInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    if not info.paths:
        _log_notes(info.notes)
        return
    if info.dry_run:
        # Like other dry-run reports, the list is data on stdout.
        ui.out("Would delete:")
        for line in _clean_lines(info):
            ui.out(line)
        return
    for item in info.paths:
        log.info("Deleted %s (%s)", item.path, ui.format_size(item.size))
    log.log(ui.SUCCESS, "Freed %s in %d path(s)", ui.format_size(info.freed), len(info.paths))
    _log_notes(info.notes)


def _clean(args: Namespace) -> None:
    if args.dry_run:
        _print_clean(clean_downloads(args.name, tag=args.tag, dry_run=True), yaml_output=args.yaml)
        return
    yes = args.yes
    if not yes and sys.stdin.isatty():
        plan = plan_clean(args.name, tag=args.tag)
        if plan.paths:
            if not ui.confirm("Delete these unused downloads?", ["Unused downloads:", *_clean_lines(plan)]):
                raise ValueError("Clean cancelled; nothing was deleted")
            yes = True
    _print_clean(clean_downloads(args.name, tag=args.tag, yes=yes), yaml_output=args.yaml)


def _print_ensure_path(info: EnsurePathInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    if info.changed:
        target = info.modified_path or info.registry_key or info.method
        log.log(ui.SUCCESS, "Added %s to PATH via %s", info.target_path, target)
    elif not info.notes:
        log.info("PATH already includes %s via %s", info.target_path, info.method)
    _log_notes(info.notes)


def _print_config_edit(info: ConfigEditInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    if info.path is None:
        log.info("Configuration editor closed")
    else:
        log.info("Configuration editor closed: %s", info.path)
    for path in info.system_paths:
        log.info("System configuration (applies below the user file): %s", path)


def _write_commit_csv(path: Path, commits: Sequence[CommitInfo]) -> None:
    with path.open("w", newline="") as file_obj:
        writer = csv.DictWriter(file_obj, fieldnames=["sha", "message", "date"])
        writer.writeheader()
        for commit in commits:
            writer.writerow({"sha": commit.sha, "message": commit.message, "date": commit.date})


def _lookup_target(args: Namespace, command: str, *, tagged: bool) -> tuple[ReleaseRemote, str | None]:
    """Return the remote and tag of a tag/release lookup ``TARGET``; ``tagged`` is true for ``get``."""
    text = args.target
    target = Remote.parse_target(text)
    remote = require_release_support(target.remote, command)
    if target.kind == "commit":
        raise ValueError(f"{command} takes a repository, tag, or release, not a commit URL: {text}")
    if target.kind in {"asset", "archive"} or target.ext is not None or target.pattern is not None or text.endswith("/*"):
        raise ValueError(f"Lookups take no selector or file: {text}. Use PROVIDER/OWNER/REPO[/TAG].")
    action = getattr(args, "tag_command", None) or getattr(args, "release_command", None)
    group = "tag" if getattr(args, "tag_command", None) else "release"
    if tagged and target.tag is None:
        raise ValueError(f"{group} get needs a tag: PROVIDER/OWNER/REPO/TAG, got {text}")
    if not tagged and target.tag is not None:
        raise ValueError(f"{group} {action} takes no tag. To look up one tag, run: gitnest {group} get {text}")
    return remote, target.tag


def _track(args: Namespace) -> None:
    if args.repo is not None:
        if any(_is_url(value) for value in args.commits):
            raise ValueError("--repo cannot be used with commit URLs; pass commit IDs with --repo")
        if not args.commits:
            raise ValueError("At least one commit ID is required with --repo")
        target = Remote.parse_release_target(args.repo)
        if target.tag is not None or target.ext is not None or target.pattern is not None or args.repo.endswith("/*"):
            raise ValueError(f"--repo takes PROVIDER/OWNER/REPO, got {args.repo}")
        commits = require_release_support(target.remote, "Commit tracking").track_commit(*args.commits)
    elif not args.commits:
        raise ValueError("At least one commit URL, or commit IDs with --repo PROVIDER/OWNER/REPO, is required")
    else:
        ids = [value for value in args.commits if not _is_url(value)]
        if ids:
            raise ValueError(f"Commit IDs need --repo PROVIDER/OWNER/REPO: {', '.join(ids)}")
        commits = []
        for url in args.commits:
            commits.extend(Remote.track_commit_url(url))

    if args.output:
        _write_commit_csv(Path(args.output), commits)
    _print_commits(commits, yaml_output=args.yaml)


def _tag(args: Namespace) -> None:
    remote, tag = _lookup_target(args, "Tag lookup", tagged=args.tag_command == "get")
    if args.tag_command == "list":
        _print_tags(remote.list_tags(), yaml_output=args.yaml)
    elif args.tag_command == "latest":
        _print_tags([remote.get_latest_tag()], yaml_output=args.yaml)
    elif args.tag_command == "get":
        _print_tags([remote.get_tag(tag)], yaml_output=args.yaml)


def _release(args: Namespace) -> None:
    remote, tag = _lookup_target(args, "Release lookup", tagged=args.release_command == "get")
    if args.release_command == "list":
        _print_releases(remote.list_releases(), yaml_output=args.yaml)
    elif args.release_command == "latest":
        _print_releases([remote._release_for(None, prerelease=args.pre)], yaml_output=args.yaml)
    elif args.release_command == "get" and tag is not None:
        _print_releases([remote.get_release(tag)], yaml_output=args.yaml)


def _download(args: Namespace) -> None:
    target = Remote.parse_target(args.target)
    remote = require_release_support(target.remote, "Download")
    if target.kind == "commit":
        raise ValueError("Commit URLs cannot be downloaded. Use a repository, release, tag, or release asset URL.")
    tag = target.tag
    ext = args.ext
    pattern: str | None = None
    filename: str | None = None
    source_archive = False
    if target.kind in {"asset", "archive"}:
        used = _selection_options(args)
        if used:
            raise ValueError(f"{', '.join(used)} cannot be used with a URL that names a file")
        if target.kind == "asset":
            filename = target.filename
        else:
            source_archive = True
            ext = target.ext
    else:
        pattern = target.pattern
        if (target.ext or pattern) and args.ext:
            raise ValueError(f"--ext cannot be used with {args.target}: its selector already sets the asset kind")
        ext = args.ext or target.ext
    names_file = filename is not None or source_archive
    platform = None if names_file else resolve_platform(args.os, args.arch)
    filters = tuple(args.asset_name or ())
    if args.dry_run:
        resolution = remote.resolve_asset(
            tag,
            ext,
            platform=platform,
            filters=filters,
            filename=filename,
            source_archive=source_archive,
            pattern=pattern,
            prerelease=args.pre,
        )
        resolution = remote.plan_digest(resolution, sha256=args.sha256, require_digest=args.require_digest)
        _print_resolution(resolution, yaml_output=args.yaml)
        return
    download = remote.download_asset(
        tag,
        ext,
        platform=platform,
        filters=filters,
        filename=filename,
        source_archive=source_archive,
        choose=_asset_chooser(),
        pattern=pattern,
        prerelease=args.pre,
        sha256=args.sha256,
        require_digest=args.require_digest,
    )
    _print_download(download, yaml_output=args.yaml)


def _parse_link(value: str) -> LinkSpec:
    name, separator, executable = value.partition(":")
    if not separator and name:
        return name, None
    if not name or not executable:
        raise ValueError(f"Link must be NAME or NAME:PATH with a non-empty name and path: {value}")
    return name, executable


def _links(args: Namespace) -> tuple[LinkSpec, ...] | None:
    return tuple(_parse_link(link) for link in args.link) if args.link is not None else None


def _install_download(args: Namespace) -> None:
    if args.origin is not None:
        raise ValueError(
            "-D/--download cannot be used with --origin: -D records the downloaded file URL as the origin itself"
        )
    conflicts = [
        name
        for name, value in (
            ("--untrusted", args.untrusted),
            ("--from", args.from_target),
            ("--tag (without --update)", args.tag is not None and not args.update),
        )
        if value
    ]
    if conflicts:
        raise ValueError(
            f"-D/--download cannot be used with {', '.join(conflicts)}: "
            "downloaded sources are trusted and the version comes from the target"
        )
    if args.id is not None and not args.update:
        raise ValueError("--id can only be used with --update")
    check_install_options(pipx=args.pipx, pipx_suffix=args.suffix)

    filters = tuple(args.asset_name or ())
    if args.dry_run:
        resolution = resolve_install_url(
            args.path,
            target_os=args.os,
            arch=args.arch,
            ext=args.ext,
            filters=filters,
            update=args.update,
            install_id=args.id,
            tag=args.tag,
            prerelease=args.pre,
            sha256=args.sha256,
            require_digest=args.require_digest,
        )
        _print_resolution(resolution, yaml_output=args.yaml)
        return
    info = install_from_url(
        args.path,
        target_os=args.os,
        arch=args.arch,
        ext=args.ext,
        filters=filters,
        keep_source=args.keep_source,
        links=_links(args),
        no_links=args.no_links,
        venv=args.venv,
        pipx=args.pipx,
        pipx_suffix=args.suffix,
        ignore_platform=args.ignore_platform,
        update=args.update,
        install_id=args.id,
        choose=_asset_chooser(),
        tag=args.tag,
        prerelease=args.pre,
        icon=args.icon,
        sha256=args.sha256,
        require_digest=args.require_digest,
    )
    _print_download_install(info, yaml_output=args.yaml)


def _install_confirm(args: Namespace) -> None:
    conflicts = [
        name
        for name, value in (
            ("-D/--download", args.download),
            ("--update", args.update),
            ("--pipx", args.pipx),
            ("--suffix", args.suffix),
            ("--ignore-platform", args.ignore_platform),
            ("--venv", args.venv),
            ("--link", args.link),
            ("--no-links", args.no_links),
            ("--icon", args.icon),
            ("--id", args.id),
            ("--tag", args.tag),
            *((option, True) for option in _selection_options(args, include_dry_run=True)),
        )
        if value
    ]
    if conflicts:
        raise ValueError(f"--confirm cannot be used with {', '.join(conflicts)}")
    provider, owner, repo, tag = _untrusted_args(args)
    if is_windows_installer_name(Path(args.path).name):
        info = confirm_windows_installer(
            args.path,
            program=args.program,
            keep_source=args.keep_source,
            untrusted=args.untrusted,
            provider=provider,
            owner=owner,
            repo=repo,
            tag=tag,
            origin=args.origin,
            sha256=args.sha256,
            require_digest=args.require_digest,
        )
        if args.yaml:
            _print_yaml(info)
            return
        programs = ", ".join(f"{item.name} {item.version}" if item.version else item.name for item in info.programs)
        log.log(
            ui.SUCCESS,
            "Confirmed Windows installer %s%s into %s",
            info.source_path.name,
            f" ({programs})" if programs else "",
            info.destination,
        )
        _log_notes(info.notes)
        return
    if args.program is not None:
        args.command_parser.error("argument --program: only for a Windows installer PATH (.msi, or .exe named setup)")
    info = confirm_system_package(
        args.path,
        keep_source=args.keep_source,
        untrusted=args.untrusted,
        provider=provider,
        owner=owner,
        repo=repo,
        tag=tag,
        origin=args.origin,
        sha256=args.sha256,
        require_digest=args.require_digest,
    )
    if args.yaml:
        _print_yaml(info)
        return
    log.log(
        ui.SUCCESS,
        "Confirmed %s package %s %s into %s",
        info.package_manager,
        info.package_name,
        info.package_version,
        info.destination,
    )
    _log_notes(info.notes)


def _install(args: Namespace) -> None:
    if args.icon is not None and args.no_links:
        args.command_parser.error("argument --icon: not allowed with argument --no-links")
    if args.program is not None and not args.confirm:
        args.command_parser.error("argument --program: requires --confirm")
    if args.confirm:
        _install_confirm(args)
        return
    if args.download:
        _install_download(args)
        return
    if _is_url(args.path):
        raise ValueError(
            f"PATH is a URL: {args.path}. Add -D/--download to fetch and install it "
            f"(gitnest install -D {args.path}), or run gitnest download first."
        )
    if _looks_like_target(args.path):
        target = Remote.parse_release_target(args.path)
        if target.remote.name == DIRECT:
            direct_owner, direct_repo = target.remote._repo_path()
            context = format_target(DIRECT, direct_owner, direct_repo, target.tag or "TAG")
            raise ValueError(
                f"PATH is a release target: {args.path}. Direct apps are downloaded manually; install the "
                f"downloaded file with: gitnest install --untrusted --from {context} PATH"
            )
        raise ValueError(
            f"PATH is a release target: {args.path}. Add -D/--download to fetch and install it "
            f"(gitnest install -D {args.path}), or run gitnest download first."
        )
    used = _selection_options(args, include_dry_run=True)
    if used:
        verb = "requires" if len(used) == 1 else "require"
        raise ValueError(f"{', '.join(used)} {verb} -D/--download")
    if args.tag is not None and not args.update:
        raise ValueError("--tag selects the installed record to replace and can only be used with --update")
    if args.id is not None and not args.update:
        raise ValueError("--id can only be used with --update")
    check_install_options(pipx=args.pipx, pipx_suffix=args.suffix)

    provider, owner, repo, from_tag = _untrusted_args(args)
    info = install(
        args.path,
        keep_source=args.keep_source,
        untrusted=args.untrusted,
        provider=provider,
        owner=owner,
        repo=repo,
        tag=args.tag if args.update else from_tag,
        links=_links(args),
        no_links=args.no_links,
        venv=args.venv,
        pipx=args.pipx,
        pipx_suffix=args.suffix,
        ignore_platform=args.ignore_platform,
        update=args.update,
        new_tag=from_tag if args.update else None,
        install_id=args.id,
        origin=args.origin,
        icon=args.icon,
        sha256=args.sha256,
        require_digest=args.require_digest,
    )
    if isinstance(info, UpdateInfo):
        _print_update(info, yaml_output=args.yaml)
    else:
        _print_install(info, yaml_output=args.yaml)


def _untrusted_args(args: Namespace) -> tuple[str | None, str | None, str | None, str | None]:
    """Return the ``--from`` context, which ``--untrusted`` requires and only it accepts."""
    if args.from_target is not None and not args.untrusted:
        raise ValueError("--from requires --untrusted; files in APP_DIR/PROVIDER/OWNER/REPO/TAG need no context")
    if args.untrusted and args.from_target is None:
        raise ValueError("--untrusted requires --from PROVIDER/OWNER/REPO/TAG")
    if args.from_target is None:
        return None, None, None, None
    return parse_from_target(args.from_target)


def _version_line(record: Any) -> str:
    active = record.data.get("link_paths") or record.data.get("shortcut_paths")
    return f"  {record.repo_key} {record.tag} (id {record.id}){'  active' if active else ''}"


def _uninstall(args: Namespace) -> None:
    yes = args.yes
    if not yes and sys.stdin.isatty():
        versions = installed_versions(args.name, tag=args.tag, install_id=args.id)
        if len(versions) > 1:
            question = f"Uninstall these {len(versions)} versions?"
            if not ui.confirm(question, [_version_line(record) for record in versions]):
                raise ValueError("Uninstall cancelled; nothing was removed")
            yes = True
    info = uninstall(
        args.name,
        keep_source=args.keep_source,
        tag=args.tag,
        install_id=args.id,
        confirm=args.confirm,
        yes=yes,
    )
    _print_uninstall(info, yaml_output=args.yaml)


def _switch(args: Namespace) -> None:
    info = switch(
        args.name,
        args.tag,
        install_id=args.id,
        links=_links(args),
        choose_links=ask_launchers if sys.stdin.isatty() else None,
        icon=args.icon,
    )
    _print_switch(info, yaml_output=args.yaml)


def _list_apps(args: Namespace) -> None:
    info = list_apps(installed=args.installed)
    for note in info.notes:
        log.warning("%s", note)
    _print_app_list(info, yaml_output=args.yaml)


def _ensure_path(args: Namespace) -> None:
    _print_ensure_path(ensure_path(), yaml_output=args.yaml)


def _config(args: Namespace) -> None:
    CONF.edit_file()
    system_paths = tuple(path for path in CONF.system_paths if path.is_file())
    _print_config_edit(ConfigEditInfo(path=CONF.path, system_paths=system_paths), yaml_output=args.yaml)


def _add_lookup_target(parser: ArgumentParser, *, tagged: bool) -> None:
    if tagged:
        help_text = "release target PROVIDER/OWNER/REPO/TAG, or a URL naming a tag or release"
    else:
        help_text = "release target PROVIDER/OWNER/REPO, or a repository URL"
    parser.add_argument("target", metavar="TARGET", help=help_text)


def _add_selection_args(parser: ArgumentParser, *, scope: str) -> None:
    parser.add_argument(
        "--ext",
        help=f"asset kind, e.g. .tar.gz, .zip, .AppImage, .whl, or executable (a bare executable without "
        f"an extension, Linux and macOS); replaces configured preferred_extensions; not with a target selector{scope}",
    )
    parser.add_argument("--os", help=f"target OS instead of this machine: linux, windows, or macos{scope}")
    parser.add_argument(
        "--arch",
        help=f"target architecture instead of this machine: x86_64, arm64, x86, or armv7{scope}",
    )
    parser.add_argument(
        "--asset-name",
        action="append",
        metavar="SUBSTR",
        help=f"keep assets whose name contains SUBSTR; ^SUBSTR excludes; repeatable, case-insensitive{scope}",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=f"show the platform, every asset, and the selection without downloading{scope}",
    )
    parser.add_argument(
        "--pre",
        action="store_true",
        help=f"without a tag, include pre-releases when choosing the latest release (default: newest stable; "
        f"GitLab tags such as -rc1, b2, .dev3 count as pre-releases){scope}",
    )


def _sha256_argument(value: str) -> str:
    """Parse ``--sha256`` with the library's rules; argparse reports a bad value as a usage error (exit 2)."""
    try:
        return parse_sha256(value)
    except ValueError as exc:
        raise ArgumentTypeError(str(exc)) from None


def _add_digest_args(parser: ArgumentParser, *, scope: str) -> None:
    parser.add_argument(
        "--sha256",
        metavar="HEX",
        type=_sha256_argument,
        help=f"SHA-256 digest the file must have ({DIGEST_FORMAT}); it replaces the forge digest and "
        f"checksum files{scope}",
    )
    parser.add_argument(
        "--require-digest",
        action="store_true",
        default=None,
        help="fail instead of accepting a file without an expected digest (default: REQUIRE_DIGEST, false)",
    )


DIGEST_HELP = (
    "Every file is verified against a SHA-256 digest before it is saved or installed:\n"
    "--sha256 HEX, else the digest the forge publishes (GitHub, for assets uploaded since\n"
    "June 2025), else a checksum file of the release (ASSET.sha256 or ASSET.sha256sum,\n"
    "then SHA256SUMS, checksums.txt, *_checksums.txt). A mismatch fails and nothing is\n"
    "installed; disagreeing or unreadable checksum files fail too. Without any digest the\n"
    "file is unverified; --require-digest (or REQUIRE_DIGEST: true) refuses it instead.\n"
    "Source archives and local files are verified only with --sha256."
)


def _parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="gitnest",
        description=(
            "Install apps from GitHub and GitLab releases, keep several versions side by side,\n"
            "and switch, update, or uninstall them. Also inspects tags and releases and tracks\n"
            "commits.\n\n"
            "Data (tag, release, track, list, --dry-run reports, and every --yaml document)\n"
            "goes to stdout. Status messages, progress bars, spinners, questions, warnings,\n"
            "and errors go to stderr; progress appears only when stderr is a terminal.\n"
            "-q/--quiet and -v/--verbose work before or after the command name."
        ),
        formatter_class=RawDescriptionHelpFormatter,
        epilog=(
            "Run gitnest without a command on an interactive terminal to open the interactive\n"
            "interface: browse installed and downloaded apps and switch, uninstall, or clean\n"
            "them. Scripts keep using the commands below.\n\n"
            "Examples:\n"
            "  gitnest\n"
            "  gitnest install -D github/astral-sh/uv\n"
            "  gitnest release latest github/astral-sh/uv\n"
            "  gitnest list --installed\n"
            "  gitnest switch uv 0.5.0\n"
            "  gitnest download --help\n\n"
            "Use gitnest COMMAND --help for command details.\n"
            "For tag/release YAML output, place --yaml before the action:\n"
            "  gitnest tag --yaml latest github/astral-sh/uv\n"
            "Every --yaml document follows a numbered schema whose documented fields stay\n"
            "stable; gitnest --yaml --version reports the gitnest version and that schema number.\n"
            "Exit status: 0 success (also a .deb/.rpm or Windows installer handoff, recognized\n"
            "by its handoff key), "
            "1 failure (stdout stays empty), 2 usage error, 130 interrupted.\n"
            "Remote operations support github.com, gitlab.com, and custom GitHub Enterprise\n"
            "and GitLab providers."
        ),
    )
    parser.add_argument("--yaml", action="store_true", help="print structured YAML output")
    parser.add_argument(
        "--version",
        action="store_true",
        help="print 'gitnest VERSION' and exit; with --yaml (before or after), a mapping with version and yaml_schema",
    )
    _add_verbosity_args(parser, default=False)
    # Optional so that --version needs no command; main() rejects a missing command otherwise.
    subparsers = parser.add_subparsers(dest="command")

    track = subparsers.add_parser(
        "track", help="Show commit summaries and optionally export CSV",
        description="Show commit IDs, messages, and dates from commit URLs, or from commit IDs\n"
        "in the repository given with --repo PROVIDER/OWNER/REPO.",
        formatter_class=RawDescriptionHelpFormatter,
        epilog="Examples:\n"
        "  gitnest track --repo github/astral-sh/uv HEAD\n"
        "  gitnest track https://github.com/astral-sh/uv/commit/SHA",
    )
    track.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    track.add_argument(
        "--repo", metavar="PROVIDER/OWNER/REPO",
        help="repository of the commit IDs, e.g. github/astral-sh/uv; not with commit URLs",
    )
    track.add_argument("--output", metavar="PATH", help="write CSV (sha, message, date), overwriting PATH; still print results")
    track.add_argument("commits", nargs="*", metavar="COMMIT", help="commit URLs, or commit IDs with --repo")
    track.set_defaults(func=_track)

    lookup_epilog = (
        "TARGET is a release target such as github/astral-sh/uv (with /TAG for get) or a URL;\n"
        "custom GitHub Enterprise and GitLab providers work the same way.\n"
        "Projects in nested groups end with '-': gitlab/GROUP/SUB/REPO/-/TAG.\n"
        "Tags match exactly: v1.2.0 is not 1.2.0."
    )
    tag = subparsers.add_parser(
        "tag", help="List or inspect repository tags",
        description="Inspect repository tags. Place --yaml before list, latest, or get.",
        formatter_class=RawDescriptionHelpFormatter,
        epilog="Examples:\n"
        "  gitnest tag latest github/astral-sh/uv\n"
        "  gitnest tag --yaml get github/astral-sh/uv/0.5.0\n\n" + lookup_epilog,
    )
    tag.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    tag_subparsers = tag.add_subparsers(dest="tag_command", required=True)
    tag_list = tag_subparsers.add_parser(
        "list", help="List repository tags",
        description="List repository tags and commit IDs returned by the provider.",
    )
    _add_lookup_target(tag_list, tagged=False)
    tag_list.set_defaults(func=_tag)
    tag_latest = tag_subparsers.add_parser(
        "latest", help="Show the first tag returned by the provider",
        description="Show the first tag in the provider's listing, not a semantic-version maximum.",
    )
    _add_lookup_target(tag_latest, tagged=False)
    tag_latest.set_defaults(func=_tag)
    tag_get = tag_subparsers.add_parser(
        "get", help="Look up an exact tag",
        description="Look up an exact tag name, including any v prefix.\nTARGET is PROVIDER/OWNER/REPO/TAG or a URL naming the tag.",
        formatter_class=RawDescriptionHelpFormatter,
        epilog="Examples:\n  gitnest tag get github/astral-sh/uv/0.5.0\n  gitnest tag --yaml get github/astral-sh/uv/0.5.0",
    )
    _add_lookup_target(tag_get, tagged=True)
    tag_get.set_defaults(func=_tag)

    release = subparsers.add_parser(
        "release", help="List or inspect releases",
        description="Inspect releases with draft/prerelease/stable classification. "
        "Place --yaml before list, latest, or get.",
        formatter_class=RawDescriptionHelpFormatter,
        epilog="Examples:\n"
        "  gitnest release latest github/astral-sh/uv\n"
        "  gitnest release --yaml get github/astral-sh/uv/0.5.0\n\n" + lookup_epilog,
    )
    release.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    release_subparsers = release.add_subparsers(dest="release_command", required=True)
    release_list = release_subparsers.add_parser(
        "list", help="List repository releases",
        description="List releases returned by the provider, with tag, classification, and name.",
    )
    _add_lookup_target(release_list, tagged=False)
    release_list.set_defaults(func=_release)
    release_latest = release_subparsers.add_parser(
        "latest", help="Show the provider's latest release",
        description="Show the newest stable release (with --pre, the newest release including pre-releases), "
        "not the latest repository tag.",
    )
    _add_lookup_target(release_latest, tagged=False)
    release_latest.add_argument(
        "--pre", action="store_true", help="include pre-releases (default: the newest stable release)"
    )
    release_latest.set_defaults(func=_release)
    release_get = release_subparsers.add_parser(
        "get", help="Look up a release by exact tag",
        description="Look up a release by exact tag.\nTARGET is PROVIDER/OWNER/REPO/TAG or a URL naming the tag.",
        formatter_class=RawDescriptionHelpFormatter,
        epilog="Examples:\n  gitnest release get github/astral-sh/uv/0.5.0\n  gitnest release --yaml get github/astral-sh/uv/0.5.0",
    )
    _add_lookup_target(release_get, tagged=True)
    release_get.set_defaults(func=_release)

    download = subparsers.add_parser(
        "download", help="Download a release asset or source archive",
        description=(
            "Download into APP_DIR/PROVIDER/OWNER/REPO/TAG/FILENAME. TARGET is a release\n"
            "target PROVIDER/OWNER/REPO[/TAG][/SELECTOR] or a URL. Without TAG, gitnest uses\n"
            "the newest stable release (--pre includes pre-releases). SELECTOR is an\n"
            "extension such as .tar.gz (like --ext) or a quoted asset-name pattern such as\n"
            "'*musl*.tar.gz' (* ? [...], any case).\n\n"
            "gitnest picks the release asset for this machine (OS, architecture, Linux libc);\n"
            "--ext, --os, --arch, --asset-name, and a pattern narrow or override that choice.\n"
            "Patterns never pick an asset for another platform; use --os/--arch for that.\n"
            "Configured assets.<os> preferences (gitnest config) choose the kind and break ties;\n"
            "--ext or a selector replaces the kind list. Remaining ties prompt on an\n"
            "interactive terminal and fail otherwise. Release asset URLs download that exact\n"
            "file; archive URLs download the source archive. Existing destinations cause an\n"
            "error.\n\n"
            "On Linux and macOS, assets without an extension whose name names an OS (such as\n"
            "asciinema-x86_64-unknown-linux-gnu) are bare executables. They rank by OS,\n"
            "architecture, and libc like other kinds but lose ties to them; --ext executable\n"
            "or a pattern selects them explicitly."
        ),
        formatter_class=RawDescriptionHelpFormatter,
        epilog=(
            "Examples (replace OWNER/REPO):\n"
            "  gitnest download github/OWNER/REPO\n"
            "  gitnest download github/OWNER/REPO/v1.0.0/.zip\n"
            "  gitnest download 'github/OWNER/REPO/v1.0.0/*musl*.tar.gz'\n"
            "  gitnest download --os macos --arch arm64 github/OWNER/REPO\n"
            "  gitnest download --ext executable github/asciinema/asciinema\n"
            "  gitnest download --dry-run https://github.com/OWNER/REPO/releases/tag/v1.0.0\n\n"
            "Tags may contain '/': github/OWNER/REPO/cli/v1.2.0/.zip uses tag cli/v1.2.0.\n"
            "Without TAG, gitnest uses the newest stable release; --pre includes pre-releases\n"
            "(GitHub's flag; on GitLab, tags such as -rc1, b2, or .dev3 and future releases).\n"
            "A tag in TARGET always wins, pre-release or not. gitnest tag latest has no channel.\n"
            "Projects in nested groups (gitlab, direct) end their path with '-', as in GitLab\n"
            "URLs: gitlab/GROUP/SUBGROUP/REPO/-/v1.0.0 names owner GROUP/SUBGROUP.\n"
            "Without a matching release asset, source archive kinds (.zip, .tar.gz; on GitLab\n"
            "also .tar and .tar.bz2) fall back to the source archive (patterns never do).\n"
            "PROVIDER is github, gitlab, or a configured custom provider. GitLab release links\n"
            "are selected by the file they deliver; --dry-run also shows their labels.\n"
            "direct (apps without a supported forge) has no downloads: download the file\n"
            "manually and use gitnest install --untrusted --from direct/PUBLISHER/APP/VERSION PATH.\n\n"
            + DIGEST_HELP
            + "\n  gitnest download --sha256 HEX github/OWNER/REPO/v1.0.0\n"
            "  gitnest download --dry-run --require-digest github/OWNER/REPO"
        ),
    )
    download.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    _add_selection_args(download, scope="")
    _add_digest_args(download, scope="")
    download.add_argument(
        "target",
        metavar="TARGET",
        help="PROVIDER/OWNER/REPO[/TAG][/SELECTOR] release target, or a GitHub or GitLab URL",
    )
    download.set_defaults(func=_download)

    install_parser = subparsers.add_parser(
        "install", help="Install or update an app from a release (-D) or a local file",
        description=(
            "Install an app from a release (-D) or from a local file, or update an installed app.\n\n"
            "With -D, PATH is a release target PROVIDER/OWNER/REPO[/TAG][/SELECTOR] or a URL:\n"
            "gitnest downloads the asset for this machine into APP_DIR first, then installs it\n"
            "(see gitnest download --help for targets).\n"
            "Without a tag, -D uses the newest stable release; --pre includes pre-releases and\n"
            "records the prerelease channel, which --update -D keeps (--pre also switches a\n"
            "stable record). To return to stable, uninstall and install again without --pre.\n\n"
            "Without -D, PATH is a file under APP_DIR/PROVIDER/OWNER/REPO/TAG/FILENAME, or any\n"
            "local file with --untrusted --from PROVIDER/OWNER/REPO/TAG. For apps without a\n"
            "supported forge (SourceForge, vendor sites, file-sharing links) use the direct\n"
            "provider: --from direct/PUBLISHER/APP/VERSION. --origin records where the file came\n"
            "from; -D records the download URL itself, and updates never keep the old origin.\n\n"
            "Archives are extracted. Successful installs remove disposable sources unless\n"
            "--keep-source is set. A pip or pipx run that fails exits 1, keeps the source,\n"
            "and records nothing.\n"
            "Files whose names mark another OS, architecture, or libc (e.g. --os/--arch picks,\n"
            "or a foreign-arch .deb) are refused before download or install; use gitnest download\n"
            "for them, or --ignore-platform to install anyway (Wine, emulation).\n\n"
            "Bare executables (one program file without an extension, Linux and macOS) stay in\n"
            "the tag directory, are made executable, and get launchers but no user-menu\n"
            "shortcuts. The file must be an ELF (Linux) or Mach-O (macOS) program for this\n"
            "machine's architecture; --ignore-platform skips only the architecture part.\n\n"
            "System packages (.deb/.rpm) are never installed by gitnest, and gitnest never runs sudo.\n"
            "-D downloads them and prints 'sudo apt install PATH && gitnest install --confirm PATH'\n"
            "(apt, dnf, or zypper; exit 0, no record); the confirm part adds --origin with\n"
            "the download URL. A local .deb/.rpm PATH exits 1 with the same command (without\n"
            "--origin). --confirm verifies the installed name and version, then\n"
            "records the package; it replaces an older record of the same package.\n\n"
            "Windows installers (.msi, or .exe named setup, installer, or install) are never\n"
            "run by gitnest. -D selects them only on request (--ext .msi/.exe, a selector such\n"
            "as '*Setup*.exe', an exact asset URL, or assets.windows.preferred_extensions),\n"
            "downloads them, and prints a PowerShell line (exit 0, no record):\n"
            "  Start-Process -Wait -FilePath 'PATH'; gitnest install --confirm 'PATH' --origin 'URL'\n"
            "A local installer PATH exits 1 with the same command. On Windows, --confirm records\n"
            "the installer run on your word (verified: false); --program NAME verifies it first:\n"
            "Windows must list an installed program whose name contains NAME (any case). It\n"
            "replaces older installer records of the repository. Front ends may run the\n"
            "installer with their own arguments, then run only the confirm command."
        ),
        formatter_class=RawDescriptionHelpFormatter,
        epilog=(
            "Examples (replace paths and repository metadata):\n"
            "  gitnest install -D github/OWNER/REPO\n"
            "  gitnest install -D github/asciinema/asciinema --link asciinema\n"
            "  gitnest install -D github/OWNER/REPO/v1.0.0 --asset-name musl\n"
            "  gitnest install -D 'github/OWNER/REPO/*musl*.tar.gz'\n"
            "  gitnest install -D https://github.com/OWNER/REPO\n"
            "  gitnest install -D --dry-run github/OWNER/REPO\n"
            "  gitnest install --update -D github/OWNER/REPO\n"
            "  gitnest install --no-links ~/.gitnest/github/OWNER/REPO/v1.0.0/app.zip\n"
            "  gitnest install --untrusted --from github/OWNER/REPO/v1.0.0 ./app.AppImage\n"
            "  gitnest install --untrusted --from direct/PUBLISHER/APP/VERSION --origin URL ./app.AppImage\n"
            "  gitnest install --pipx ~/.gitnest/github/OWNER/REPO/v1.0.0/app.whl\n"
            "  gitnest install --update --tag v1.0.0 ~/.gitnest/github/OWNER/REPO/v2.0.0/app.zip\n"
            "  gitnest install -D github/OWNER/REPO/.deb\n"
            "  gitnest install --confirm ~/.gitnest/github/OWNER/REPO/v1.2.0/app_1.2.0_amd64.deb\n"
            "  gitnest install -D 'github/OWNER/REPO/*Setup*.exe'\n"
            "  gitnest install --confirm --program APP ~/.gitnest/github/OWNER/REPO/v1.2.0/APP-Setup-1.2.0.exe\n\n"
            "-D also accepts repository, /releases/latest, /releases/tag/TAG, /tree/TAG,\n"
            "/releases/download/TAG/FILE (exact file), and /archive/refs/tags/TAG.ext URLs.\n"
            "An already downloaded file of the expected size is reused; if the install\n"
            "fails, the downloaded file is kept and the error shows how to retry.\n"
            "--update -D checks the target tag before downloading, reuses the active version's\n"
            "selection options and pattern unless new ones are given, and keeps the installed\n"
            "asset kind (e.g. AppImage) over configured preferences unless --ext or a selector\n"
            "sets the kind. Quote patterns so the shell passes them unchanged.\n\n"
            "Without link flags, new installs ask (on interactive stdin only) which executables\n"
            "get launchers, then each launcher name; Enter accepts the proposed name (the\n"
            "repository name, or REPO-STEM for several). Taken or invalid names are asked\n"
            "again. Non-interactive installs skip links. Every launcher also gets a user-menu\n"
            "shortcut of the same name (bare executables get none, so --icon is not used\n"
            "for them); the result lists both. Installing another version of an app with an\n"
            "active version (one with launchers) adds it inactive, without launchers or\n"
            "questions; gitnest switch NAME TAG activates it.\n"
            "Launchers go to the launcher directory (see gitnest ensurepath --help). If a launcher\n"
            "name is taken, the install fails before creating any launcher: pick another\n"
            "name with --link or use --no-links.\n"
            "--link NAME:PATH names the executable (PATH inside the installed version). --link NAME\n"
            "picks it among the executables gitnest would offer: the one named NAME, ignoring case,\n"
            ".AppImage, and Windows suffixes such as .exe, else the only one. -l rg links rg on\n"
            "Linux and macOS and rg.exe on Windows. When neither picks exactly one, the install\n"
            "fails listing the executables; pass NAME:PATH then. pipx apps, wheels, app bundles,\n"
            "and the handed-off Windows installers and system packages ignore --link.\n"
            "On Linux each shortcut shows the app's icon: an AppImage's own (gitnest runs the\n"
            "AppImage's runtime with --appimage-extract to read it; the app does not start), or\n"
            "one an archive ships for the linked executable (its desktop entry, or a single\n"
            "share/icons/hicolor icon). Otherwise the shortcut has no icon. --icon PATH sets it\n"
            "(relative to the installed version, or an absolute path that is copied into it);\n"
            "updates keep an --icon image and detect other icons again. Windows and macOS\n"
            "shortcuts carry no icon.\n"
            "Updates of archives, AppImages, bare executables, and standalone .exe files install\n"
            "the new version beside the old one and move the active version's launchers to it\n"
            "(gitnest switch); the old version stays installed, inactive, for rollback. If the\n"
            "switch fails, the new version is removed and the old one stays active.\n"
            "KEEP_VERSIONS (default 3, gitnest config) then uninstalls the oldest inactive\n"
            "versions; the active one is never removed. --no-links installs the new version\n"
            "inactive. pipx updates replace the\n"
            "old version. --venv wheels, Windows installers, and system packages cannot be\n"
            "updated with --update PATH; install the new release with -D and confirm it.\n"
            "APP_DIR defaults to ~/.gitnest and install records live in APP_DIR/installs.yaml.\n\n"
            + DIGEST_HELP
            + "\nA reused download that fails is removed, unless an installed version uses it;\n"
            "the error then suggests the same install -D command. A local file is always kept.\n"
            "Handoff confirm commands carry the verified digest; records keep the file's digest\n"
            "and verification (gitnest list). .app directories cannot be verified.\n"
            "  gitnest install -D --require-digest github/OWNER/REPO\n"
            "  gitnest install --untrusted --from direct/PUBLISHER/APP/1.0 --sha256 HEX ./app.AppImage"
        ),
    )
    install_parser.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    install_parser.add_argument(
        "-D",
        "--download",
        action="store_true",
        help="treat PATH as a release target or URL and download it into APP_DIR before installing",
    )
    _add_selection_args(install_parser, scope="; requires -D")
    _add_digest_args(install_parser, scope="; for local files the only digest")
    install_parser.add_argument("-k", "--keep-source", action="store_true", help="keep sources; with --update also keep the directories of versions that retention removes")
    install_parser.add_argument("-u", "--untrusted", action="store_true", help="allow sources outside the downloaded layout; requires --from (not a sandbox)")
    install_parser.add_argument(
        "--from",
        dest="from_target",
        metavar="PROVIDER/OWNER/REPO/TAG",
        help="release that an --untrusted source belongs to; with --update, TAG is the new tag; "
        "nested owners end the project with '-': direct/GROUP/SUB/APP/-/TAG",
    )
    install_parser.add_argument(
        "--origin",
        metavar="TEXT",
        help="where PATH came from (a URL or text such as sourceforge), recorded for display only; "
        "not with -D, which records the download URL",
    )
    install_parser.add_argument(
        "-t", "--tag", help="with --update: installed tag whose selection options and kind carry over (default: the active version)"
    )
    install_parser.add_argument("--id", help="with --update: install record ID whose settings carry over; see gitnest list --installed")
    install_parser.add_argument(
        "--update", action="store_true", help="install PATH as the new version of an installed app and make it active"
    )
    install_parser.add_argument(
        "--confirm",
        action="store_true",
        help="record a .deb/.rpm PATH after the system package manager installed it (verifies the package "
        "name and version), or a Windows installer PATH after it ran (Windows only)",
    )
    install_parser.add_argument(
        "--program",
        metavar="NAME",
        help="with --confirm for a Windows installer: require an installed program whose name contains NAME "
        "(any case) and record it; pick a distinctive name",
    )
    install_parser.add_argument("--venv", metavar="PATH", help="existing venv root containing pyvenv.cfg for wheels; unavailable with --update")
    install_parser.add_argument("--pipx", action="store_true", help="install a Python app asset with pipx")
    install_parser.add_argument(
        "--ignore-platform",
        action="store_true",
        help="install a file whose name marks another OS, architecture, or libc (Wine, emulation)",
    )
    install_parser.add_argument("--suffix", help="pipx --suffix for --pipx installs: the app becomes PACKAGE+SUFFIX, so a second copy can coexist")
    link_group = install_parser.add_mutually_exclusive_group()
    link_group.add_argument(
        "-l",
        "--link",
        action="append",
        metavar="NAME[:PATH]",
        help="name a launcher for an installed executable (PATH inside the version; without it, the executable "
        "named NAME or the only one); repeatable, skips the question",
    )
    link_group.add_argument("--no-links", action="store_true", help="skip command links and user-menu shortcuts")
    install_parser.add_argument(
        "--icon",
        metavar="PATH",
        help="icon of the Linux user-menu shortcuts instead of the detected one: a .png, .svg, or .xpm file "
        "relative to the installed version, or an absolute path (copied into it); not with --no-links; "
        "ignored with a note on Windows and macOS",
    )
    install_parser.add_argument(
        "path",
        metavar="PATH",
        help="local asset under APP_DIR/PROVIDER/OWNER/REPO/TAG/FILENAME, or with -D a release target or URL",
    )
    install_parser.set_defaults(func=_install)

    uninstall_parser = subparsers.add_parser(
        "uninstall", help="Remove an installed app, or one of its versions",
        description="Without --tag or --id, remove every installed version of the app; when that is more than one, "
        "gitnest lists them and asks on an interactive terminal (-y/--yes skips the question; without a terminal and "
        "without -y nothing is removed and the command fails). --tag/--id remove one version; if it was the active "
        "version (the one with launchers), its launchers move to the most recently installed remaining version, "
        "which gitnest reports as now active. "
        "Each version's recorded launchers, metadata, and normally its whole repo/tag directory are removed; "
        "launchers that no longer point to the app (e.g. replaced by another tool) are kept with a note; "
        "pipx uninstall runs first when recorded (if it fails, that version stays). For Windows installer records "
        "gitnest removes only its record and files: remove the program from Windows Settings > Apps. "
        "For .deb/.rpm system packages, gitnest prints 'sudo apt remove PKG && gitnest uninstall --confirm "
        "PROVIDER/OWNER/REPO --id ID' "
        "(exit 0) and keeps the record; --confirm checks the package is gone, then removes the record. "
        "With --yaml, each removed version is an item of 'removed'; a system package handoff is its 'handoff' "
        "mapping with package_manager, package_name, command, and confirm_command (the gitnest uninstall --confirm "
        "part alone).",
        epilog="Examples: gitnest uninstall github/OWNER/REPO -y; gitnest uninstall REPO --tag v1.0.0.",
    )
    uninstall_parser.add_argument(
        "--yaml",
        action="store_true",
        default=SUPPRESS,
        help="print structured YAML output",
    )
    uninstall_parser.add_argument("-k", "--keep-source", action="store_true", help="keep destination files; still remove launchers, metadata, and pipx apps")
    uninstall_parser.add_argument("--tag", help="remove only this installed tag; must also match --id if supplied")
    uninstall_parser.add_argument(
        "-y", "--yes", action="store_true", help="remove several versions without asking"
    )
    uninstall_parser.add_argument("--id", help="select an install record ID; see gitnest list --installed")
    uninstall_parser.add_argument(
        "--confirm",
        action="store_true",
        help="for system package records: verify the package was removed, then delete the record",
    )
    uninstall_parser.add_argument(
        "name",
        metavar="NAME",
        help="PROVIDER/OWNER/REPO, or any trailing part of whole segments (OWNER/REPO, SUBGROUP/REPO, "
        "or the repository name) that identifies one repository",
    )
    uninstall_parser.set_defaults(func=_uninstall)

    switch_parser = subparsers.add_parser(
        "switch", help="Make another installed version of an app active",
        description="Move the launchers and user-menu shortcuts of an app's active version to the installed version\n"
        "TAG, keeping their names. Each launcher runs the same executable inside TAG: the same\n"
        "relative path for archives, and TAG's own file for AppImages, bare executables, and\n"
        "standalone .exe files. The previous version stays installed, inactive. Only archives,\n"
        "AppImages, bare executables, and standalone .exe files can switch. Nothing changes when\n"
        "an executable is missing in TAG or a launcher name is held by a file that is not a\n"
        "launcher of this app. Bare executable versions have no user-menu shortcuts: switching\n"
        "to one removes the app's shortcuts, and switching back creates them again.\n\n"
        "-l NAME:PATH gives TAG exactly those launchers (PATH inside TAG); other launchers of the\n"
        "previous version are removed. -l NAME picks the executable of TAG named NAME (ignoring\n"
        "case, .AppImage, and suffixes such as .exe), else TAG's only executable, as install does.\n"
        "With no active version, gitnest asks which executables get launchers on an interactive\n"
        "terminal; otherwise pass -l.\n\n"
        "On Linux the shortcuts show the icon stored with TAG (none for versions installed before\n"
        "gitnest recorded icons). --icon PATH sets TAG's icon; with the active TAG it only rewrites\n"
        "its shortcuts.",
        formatter_class=RawDescriptionHelpFormatter,
        epilog="Examples:\n"
        "  gitnest switch fd v9.0.0                          # roll back to v9.0.0\n"
        "  gitnest switch github/OWNER/REPO v2.0.0 -l tool:bin/tool\n"
        "  gitnest switch joplin v3.7.24 -l joplin            # the AppImage of v3.7.24\n"
        "  gitnest switch tool v2.0.0 --icon share/pixmaps/tool.svg\n\n"
        "gitnest list --installed marks the active version; it also warns about an interrupted\n"
        "switch and names the gitnest switch command that completes it.",
    )
    switch_parser.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    switch_parser.add_argument("--id", help="install record ID, when several records have TAG; see gitnest list --installed")
    switch_parser.add_argument(
        "-l", "--link", action="append", metavar="NAME[:PATH]",
        help="give TAG exactly these launchers, PATH relative to TAG (without it, the executable named NAME "
        "or the only one); repeatable",
    )
    switch_parser.add_argument(
        "--icon",
        metavar="PATH",
        help="set TAG's Linux shortcut icon: a .png, .svg, or .xpm file relative to TAG, or an absolute path "
        "(copied into TAG); works on the active version too; ignored with a note on Windows and macOS",
    )
    switch_parser.add_argument(
        "name",
        metavar="NAME",
        help="PROVIDER/OWNER/REPO, or any trailing part of whole segments that identifies one installed repository",
    )
    switch_parser.add_argument("tag", metavar="TAG", help="installed tag to make active")
    switch_parser.set_defaults(func=_switch)

    list_parser = subparsers.add_parser(
        "list", help="Show downloaded and installed apps",
        description="Show apps grouped by provider, owner, repository, and tag. Starred rows are installed records; "
        "'active' marks the version whose launchers are in use. "
        "Downloads are read from APP_DIR/PROVIDER/OWNER/REPO/TAG; other directories in APP_DIR are ignored. "
        "Missing APP_DIR or metadata is an empty result.",
        epilog="Examples: gitnest list; gitnest list --installed --yaml",
    )
    list_parser.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    list_parser.add_argument("-i", "--installed", action="store_true", help="show metadata-installed records only, including missing destinations")
    list_parser.set_defaults(func=_list_apps)

    clean_parser = subparsers.add_parser(
        "clean", help="Delete downloads that no installed version uses",
        description="Delete unused downloads: tag directories APP_DIR/PROVIDER/OWNER/REPO/TAG that no install\n"
        "record uses, and partial downloads (*.part). Installed versions, active or not, are never\n"
        "deleted, nor is anything inside them except partial downloads; use gitnest uninstall for them.\n"
        "Directories outside the provider layout are ignored. Repository, owner, and provider\n"
        "directories left empty are removed.\n\n"
        "gitnest lists the paths with their sizes and asks on an interactive terminal; -y/--yes skips\n"
        "the question. Without a terminal and without -y, nothing is deleted and the command\n"
        "fails. --dry-run only lists the paths. Do not run it while a download is in progress.",
        formatter_class=RawDescriptionHelpFormatter,
        epilog="Examples:\n"
        "  gitnest clean --dry-run\n"
        "  gitnest clean NAME -y\n"
        "  gitnest clean github/OWNER/REPO --tag v1.0.0",
    )
    clean_parser.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    clean_parser.add_argument("--tag", help="clean only this tag directory; requires NAME")
    clean_parser.add_argument("--dry-run", action="store_true", help="list what would be deleted, without asking or deleting")
    clean_parser.add_argument("-y", "--yes", action="store_true", help="delete without asking")
    clean_parser.add_argument(
        "name",
        metavar="NAME",
        nargs="?",
        help="PROVIDER/OWNER/REPO, or any trailing part of whole segments, of a downloaded or installed "
        "repository; default: every repository",
    )
    clean_parser.set_defaults(func=_clean)

    ensurepath = subparsers.add_parser(
        "ensurepath", help="Add the launcher directory to your user PATH",
        description="Create the launcher directory and add it to the user PATH if missing. "
        "The launcher directory is BIN_DIR from the configuration, else $XDG_BIN_HOME, else ~/.local/bin "
        "(%USERPROFILE%\\.local\\bin on Windows); it is shared with tools such as pipx and uv. "
        "Updates shell startup files on POSIX or the user registry/PowerShell profile on Windows.",
        epilog="Open a new shell after changes. Example: gitnest ensurepath",
    )
    ensurepath.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    ensurepath.set_defaults(func=_ensure_path)

    config = subparsers.add_parser(
        "config", help="Edit the user configuration",
        description="Open the user configuration file (on Linux, ~/.config/gitnest/conf.yaml) in Confease's "
        "embedded terminal editor. A missing file opens with the built-in defaults as comments. "
        "Configure APP_DIR (default ~/.gitnest), BIN_DIR (launcher directory), github.token, and per-OS assets.<os>.preferred_extensions/"
        "preferred_variants here; malformed files can be repaired. A custom provider is a top-level entry NAME with "
        "url, provider (github, gitlab, or gitea), and optional api_url and token; provider: github is a GitHub "
        "Enterprise instance with its API at url/api/v3, provider: gitlab a self-managed GitLab with its API at "
        "url/api/v4. Each instance has its own token (github.token for "
        "github.com, gitlab.token for gitlab.com, NAME.token for NAME), sent only to that instance's web and API hosts. "
        "The environment variables GH_TOKEN, then GITHUB_TOKEN (github.com only), and GITLAB_TOKEN (gitlab.com only) "
        "take precedence over the configuration file; no variable applies to other instances.",
        epilog="F2/F3 validates and saves; Ctrl-Q cancels without changes. An interactive terminal is required. "
        "Example: gitnest config. --yaml reports the config path, not configuration values.",
    )
    config.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    config.set_defaults(func=_config)

    _set_command_parsers(parser)
    return parser


def _add_verbosity_args(parser: ArgumentParser, *, default: Any) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        default=default,
        help="show only warnings, errors, and questions on stderr; no progress indicators",
    )
    group.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=default,
        help="also show debug detail on stderr, such as requested URLs and written or removed files",
    )


def _set_command_parsers(parser: ArgumentParser) -> None:
    """Record each command's own parser so unknown arguments are reported with its usage.

    Every command parser also accepts -q/--quiet and -v/--verbose, so they work after the command name.
    Their default is ``SUPPRESS`` so that a command parser leaves a root-level ``-q``/``-v`` in place.
    """
    for action in parser._subparsers._group_actions if parser._subparsers else ():
        for command_parser in getattr(action, "choices", {}).values():
            command_parser.set_defaults(command_parser=command_parser)
            _add_verbosity_args(command_parser, default=SUPPRESS)
            _set_command_parsers(command_parser)


def _error_message(error: Exception) -> str:
    """Return the CLI text for ``error``; HTTP errors from a provider instance get the likely cause."""
    message = str(error) or type(error).__name__
    if isinstance(error, requests.HTTPError):
        return explain_http_error(error) or message
    return message


def _interactive_terminal() -> bool:
    """Return whether stdin and stdout are both terminals, so the terminal UI may open."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _verbosity(args: Namespace, parser: ArgumentParser) -> int:
    """Return the ui verbosity; -q and -v may come before and after the command name, but not both."""
    if args.quiet and args.verbose:
        getattr(args, "command_parser", parser).error("-q/--quiet and -v/--verbose cannot be used together")
    if args.quiet:
        return ui.QUIET
    return ui.VERBOSE if args.verbose else ui.NORMAL


def main(argv: Sequence[str] | None = None) -> None:
    """Run the gitnest CLI: status on stderr, data on stdout, exit 1 on errors, 2 on usage, 130 on Ctrl-C.

    Without a command, ``--yaml``, or ``--version``, and with stdin and stdout on a terminal, it opens
    the terminal UI (:func:`gitnest.tui.run`) and returns when the user quits it.
    """
    parser = _parser()
    ui.configure(ui.NORMAL)  # errors raised before the verbosity is known are still reported
    try:
        args, extras = parser.parse_known_args(argv)
        if extras:
            getattr(args, "command_parser", parser).error(f"unrecognized arguments: {' '.join(extras)}")
        ui.configure(_verbosity(args, parser))
        if args.version:
            _print_version(yaml_output=args.yaml)
            return
        if args.command is None:
            if not args.yaml and _interactive_terminal():
                # Lazy: commands never import Textual (a test checks that gitnest.__main__ does not).
                from . import tui

                tui.run()
                return
            parser.error("a command is required (or --version)")
        args.func(args)
    except KeyboardInterrupt:
        log.error("Interrupted")
        raise SystemExit(130) from None
    except Exception as error:
        # The CLI owns presentation; library callers still receive the original exceptions.
        message = _error_message(error)
        notes = getattr(error, "__notes__", ())
        log.error("%s", "\n".join((message, *notes)))
        log.debug("Traceback of the error above", exc_info=error)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
