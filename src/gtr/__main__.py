from __future__ import annotations

import csv
from argparse import SUPPRESS, ArgumentParser, Namespace, RawDescriptionHelpFormatter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any

import yaml
from rich.console import Console, Group
from rich.markup import escape
from rich.panel import Panel

from .config import CONF
from .remotes import CommitInfo, DownloadInfo, Github, ReleaseInfo, Remote, RemoteURLTarget, TagInfo
from .utils import (
    AppListInfo,
    EnsurePathInfo,
    InstallInfo,
    ListItemInfo,
    UninstallInfo,
    UpdateInfo,
    ensure_path,
    install,
    list_apps,
    uninstall,
)


@dataclass(frozen=True)
class ConfigEditInfo:
    path: Path | None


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
    print(yaml.safe_dump(_model(value), sort_keys=False).rstrip())


def _print_commits(commits: Sequence[CommitInfo], *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(commits)
        return
    for commit in commits:
        print(commit)


def _print_tags(tags: Sequence[TagInfo], *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(tags)
        return
    for tag in tags:
        print(f"{tag.name} {tag.sha}")


def _print_releases(releases: Sequence[ReleaseInfo], *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(releases)
        return
    for release in releases:
        print(f"{release.tag_name} {release.classification} {release.name or ''}".rstrip())


def _print_download(download: DownloadInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(download)
        return
    print(f"Downloaded {download.filename} to {download.path}")


def _print_install(info: InstallInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    process = ""
    if info.exit_code is not None:
        process = f" exit_code={info.exit_code}"
    print(
        f"Installed {info.source_path.name} as {info.kind} into {info.destination} "
        f"source_removed={info.source_removed}{process}"
    )


def _print_update(info: UpdateInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    print(
        f"Updated {info.owner}/{info.repo} {info.old_tag} -> {info.new_tag} "
        f"old_id={info.old_install_id} new_kind={info.install.kind}"
    )


def _print_uninstall(info: UninstallInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    pipx = f" pipx_exit_code={info.pipx_exit_code}" if info.pipx_exit_code is not None else ""
    print(
        f"Uninstalled {info.owner}/{info.repo} {info.tag} id={info.install_id} "
        f"removed_paths={len(info.removed_paths)} kept_paths={len(info.kept_paths)}{pipx}"
    )


def _list_item_line(item: ListItemInfo) -> str:
    marker = "*" if item.installed else " "
    parts = [f"{marker} {escape(item.name)}", escape(item.kind)]
    if item.install_id is not None:
        parts.append(f"id={escape(item.install_id)}")
    if item.missing:
        parts.append("missing")
    if item.content_counts:
        counts = " ".join(f"{escape(kind)}={count}" for kind, count in sorted(item.content_counts.items()))
        parts.append(counts)
    return "  ".join(parts)


def _print_app_list(info: AppListInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return

    console = Console()
    if not info.owners:
        message = "No installed apps found." if info.installed_only else "No apps found."
        console.print(Panel(message, title="gtr"))
        return

    owner_panels = []
    for owner in info.owners:
        repo_panels = []
        for repo in owner.repos:
            lines: list[str] = []
            for tag in repo.tags:
                lines.append(f"[bold]{escape(tag.name)}[/bold]")
                lines.extend(_list_item_line(item) for item in tag.items)
            repo_panels.append(Panel("\n".join(lines), title=escape(repo.name)))
        owner_panels.append(Panel(Group(*repo_panels), title=escape(owner.name)))
    console.print(Group(*owner_panels))


def _print_ensure_path(info: EnsurePathInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    if info.changed:
        target = info.modified_path or info.registry_key or info.method
        print(f"Added {info.target_path} to PATH via {target}")
    else:
        print(f"PATH already includes {info.target_path} via {info.method}")


def _print_config_edit(info: ConfigEditInfo, *, yaml_output: bool) -> None:
    if yaml_output:
        _print_yaml(info)
        return
    if info.path is None:
        print("Configuration editor closed")
    else:
        print(f"Configuration editor closed: {info.path}")


def _write_commit_csv(path: Path, commits: Sequence[CommitInfo]) -> None:
    with path.open("w", newline="") as file_obj:
        writer = csv.DictWriter(file_obj, fieldnames=["sha", "message", "date"])
        writer.writeheader()
        for commit in commits:
            writer.writerow({"sha": commit.sha, "message": commit.message, "date": commit.date})


def _url_target(args: Namespace, command: str) -> RemoteURLTarget | None:
    url = getattr(args, "url", None)
    if url is None:
        return None
    if getattr(args, "owner", None) is not None or getattr(args, "repo", None) is not None:
        raise ValueError("--url cannot be used with --owner or --repo")
    target = Remote.parse_url_target(url)
    if not isinstance(target.remote, Github):
        raise ValueError(f"{command} is not implemented for provider: {target.remote.provider}")
    return target


def _github(args: Namespace, command: str) -> tuple[Github, RemoteURLTarget | None]:
    target = _url_target(args, command)
    if target is not None:
        if not isinstance(target.remote, Github):
            raise ValueError(f"{command} is not implemented for provider: {target.remote.provider}")
        return target.remote, target
    if args.owner is None or args.repo is None:
        raise ValueError("--owner and --repo are required unless --url is provided")
    return Github(owner=args.owner, repo=args.repo), None


def _target_tag(target: RemoteURLTarget | None, explicit: str | None, *, name: str = "TAG") -> str:
    if target is not None:
        if explicit is not None:
            raise ValueError(f"--url cannot be used with {name}")
        if target.tag is None:
            raise ValueError(f"--url must include a tag for {name}")
        return target.tag
    if explicit is None:
        raise ValueError(f"{name} is required unless --url includes a tag")
    return explicit


def _track(args: Namespace) -> None:
    if args.url is not None:
        if args.owner is not None or args.repo is not None or args.commits:
            raise ValueError("--url cannot be used with --owner, --repo, or commits")
        commits = Remote.track_commit_url(args.url)
    elif not args.commits:
        raise ValueError("At least one commit ID or URL is required")
    elif (args.owner is None) != (args.repo is None):
        raise ValueError("--owner and --repo must be provided together")
    elif args.owner and args.repo:
        commits = Github(owner=args.owner, repo=args.repo).track_commit(*args.commits)
    else:
        commits = []
        for url in args.commits:
            commits.extend(Remote.track_commit_url(url))

    if args.output:
        _write_commit_csv(Path(args.output), commits)
    _print_commits(commits, yaml_output=args.yaml)


def _tag(args: Namespace) -> None:
    github, target = _github(args, "Tag lookup")
    if args.tag_command == "list":
        _print_tags(github.list_tags(), yaml_output=args.yaml)
    elif args.tag_command == "latest":
        _print_tags([github.get_latest_tag()], yaml_output=args.yaml)
    elif args.tag_command == "get":
        tag = _target_tag(target, args.tag)
        _print_tags([github.get_tag(tag)], yaml_output=args.yaml)


def _release(args: Namespace) -> None:
    github, target = _github(args, "Release lookup")
    if args.release_command == "list":
        _print_releases(github.list_releases(), yaml_output=args.yaml)
    elif args.release_command == "latest":
        _print_releases([github.get_latest_release()], yaml_output=args.yaml)
    elif args.release_command == "get":
        tag = _target_tag(target, args.tag)
        _print_releases([github.get_release(tag)], yaml_output=args.yaml)


def _download(args: Namespace) -> None:
    github, target = _github(args, "Download")
    tag = args.tag
    ext = args.ext
    if target is not None:
        if args.tag is not None:
            raise ValueError("--url cannot be used with --tag")
        tag = target.tag
        ext = ext or target.ext
    if ext is None:
        raise ValueError("--ext is required unless --url includes a filename extension")
    download = github.download_asset(tag, ext)
    _print_download(download, yaml_output=args.yaml)


def _parse_link(value: str) -> tuple[str, str]:
    name, separator, executable = value.partition(":")
    if not separator or not name or not executable:
        raise ValueError(f"Link must use name:PATH: {value}")
    return name, executable


def _install(args: Namespace) -> None:
    has_context = args.owner is not None or args.repo is not None or args.tag is not None
    if args.update:
        if args.untrusted and (args.owner is None or args.repo is None or args.new_tag is None):
            raise ValueError("--owner, --repo, and --new-tag must be provided with --untrusted --update")
        if not args.untrusted and (args.owner is not None or args.repo is not None or args.new_tag is not None):
            raise ValueError("--owner, --repo, and --new-tag can only be used with --untrusted --update")
    elif args.untrusted:
        if args.owner is None or args.repo is None or args.tag is None:
            raise ValueError("--owner, --repo, and --tag must be provided with --untrusted")
    elif has_context:
        raise ValueError("--owner, --repo, and --tag can only be used with --untrusted")
    if not args.update and (args.new_tag is not None or args.id is not None):
        raise ValueError("--new-tag and --id can only be used with --update")
    if args.name is not None and not args.pipx:
        raise ValueError("--name can only be used with --pipx")

    info = install(
        args.path,
        keep_source=args.keep_source,
        untrusted=args.untrusted,
        owner=args.owner,
        repo=args.repo,
        tag=args.tag,
        links=tuple(_parse_link(link) for link in args.link)
        if args.link is not None
        else None,
        no_links=args.no_links,
        venv=args.venv,
        pipx=args.pipx,
        pipx_name=args.name,
        update=args.update,
        new_tag=args.new_tag,
        install_id=args.id,
    )
    if isinstance(info, UpdateInfo):
        _print_update(info, yaml_output=args.yaml)
    else:
        _print_install(info, yaml_output=args.yaml)


def _uninstall(args: Namespace) -> None:
    info = uninstall(
        args.name,
        keep_source=args.keep_source,
        tag=args.tag,
        install_id=args.id,
    )
    _print_uninstall(info, yaml_output=args.yaml)


def _list_apps(args: Namespace) -> None:
    _print_app_list(list_apps(installed=args.installed), yaml_output=args.yaml)


def _ensure_path(args: Namespace) -> None:
    _print_ensure_path(ensure_path(), yaml_output=args.yaml)


def _config(args: Namespace) -> None:
    CONF.edit_file()
    config_path = getattr(CONF, "_path", None)
    path = Path(config_path).expanduser() if config_path is not None else None
    _print_config_edit(
        ConfigEditInfo(path=path),
        yaml_output=args.yaml,
    )


def _add_repo_args(parser: ArgumentParser) -> None:
    parser.add_argument("--owner", help="GitHub owner; required with --repo unless --url is used")
    parser.add_argument("--repo", help="GitHub repository name; required with --owner unless --url is used")
    parser.add_argument("--url", help="GitHub URL supplying repository and optional tag; replaces explicit selectors")


def _parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="gtr",
        description="Track GitHub commits, inspect releases, and download and manage app assets.",
        formatter_class=RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gtr release latest --owner astral-sh --repo uv\n"
            "  gtr list --installed\n"
            "  gtr download --help\n\n"
            "Use gtr COMMAND --help for command details.\n"
            "For tag/release YAML output, place --yaml before the action:\n"
            "  gtr tag --yaml latest --owner astral-sh --repo uv\n"
            "Remote operations currently support GitHub only."
        ),
    )
    parser.add_argument("--yaml", action="store_true", help="print structured YAML output")
    subparsers = parser.add_subparsers(dest="command", required=True)

    track = subparsers.add_parser(
        "track", help="Show commit summaries and optionally export CSV",
        description="Show commit IDs, messages, and dates from commit URLs or repository-scoped IDs.",
        epilog="Example: gtr track --owner astral-sh --repo uv HEAD. "
        "Use --url alone, or positional URLs without --owner/--repo.",
    )
    track.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    track.add_argument("--owner", help="GitHub repository owner; provide together with --repo")
    track.add_argument("--repo", help="GitHub repository name; provide together with --owner")
    track.add_argument("--url", help="one commit URL; replaces positional commits and --owner/--repo")
    track.add_argument("--output", metavar="PATH", help="write CSV (sha, message, date), overwriting PATH; still print results")
    track.add_argument("commits", nargs="*", metavar="COMMIT", help="commit URLs, or IDs with --owner and --repo")
    track.set_defaults(func=_track)

    tag = subparsers.add_parser(
        "tag", help="List or inspect repository tags",
        description="Inspect GitHub tags. Place --yaml before list, latest, or get.",
        epilog="Example: gtr tag latest --owner astral-sh --repo uv",
    )
    tag.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    tag_subparsers = tag.add_subparsers(dest="tag_command", required=True)
    tag_list = tag_subparsers.add_parser(
        "list", help="List tags returned by GitHub",
        description="List repository tags and commit IDs returned by GitHub.",
    )
    _add_repo_args(tag_list)
    tag_list.set_defaults(func=_tag)
    tag_latest = tag_subparsers.add_parser(
        "latest", help="Show the first tag returned by GitHub",
        description="Show the first tag in GitHub's listing, not a semantic-version maximum.",
    )
    _add_repo_args(tag_latest)
    tag_latest.set_defaults(func=_tag)
    tag_get = tag_subparsers.add_parser(
        "get", help="Look up an exact tag",
        description="Look up an exact tag name, including any v prefix. Supply TAG or a tag-bearing --url.",
    )
    _add_repo_args(tag_get)
    tag_get.add_argument("tag", nargs="?", metavar="TAG", help="exact tag name; omit when --url includes the tag")
    tag_get.set_defaults(func=_tag)

    release = subparsers.add_parser(
        "release", help="List or inspect releases",
        description="Inspect GitHub releases with draft/prerelease/stable classification. "
        "Place --yaml before list, latest, or get.",
        epilog="Example: gtr release latest --owner astral-sh --repo uv",
    )
    release.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    release_subparsers = release.add_subparsers(dest="release_command", required=True)
    release_list = release_subparsers.add_parser(
        "list", help="List releases returned by GitHub",
        description="List releases returned by GitHub, with tag, classification, and name.",
    )
    _add_repo_args(release_list)
    release_list.set_defaults(func=_release)
    release_latest = release_subparsers.add_parser(
        "latest", help="Show GitHub's latest release",
        description="Show GitHub's latest release, not the latest repository tag.",
    )
    _add_repo_args(release_latest)
    release_latest.set_defaults(func=_release)
    release_get = release_subparsers.add_parser(
        "get", help="Look up a release by exact tag",
        description="Look up a release by exact tag. Supply TAG or a tag-bearing --url.",
    )
    _add_repo_args(release_get)
    release_get.add_argument("tag", nargs="?", metavar="TAG", help="exact release tag; omit when --url includes the tag")
    release_get.set_defaults(func=_release)

    download = subparsers.add_parser(
        "download", help="Download a release asset or source archive",
        description="Download by format into APP_DIR/owner/repo/tag/filename. "
        "Existing destinations and multiple matching assets cause an error. "
        "URL filenames select a format, not an exact asset name.",
        epilog="Example (replace OWNER/REPO): gtr download --owner OWNER --repo REPO --ext .whl. "
        "Source-archive fallback is available only for archive formats.",
    )
    download.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    _add_repo_args(download)
    download.add_argument("--tag", help="exact release tag (default: latest release); replaced by --url")
    download.add_argument("--ext", help="asset format, e.g. .tar.gz, .zip, or .whl; required unless inferred from --url")
    download.set_defaults(func=_download)

    install_parser = subparsers.add_parser(
        "install", help="Install a local asset, or update an existing app",
        description=(
            "Install from APP_DIR/owner/repo/tag/filename, or use --untrusted with explicit\n"
            "context for other local sources. Archives are extracted; installer-like Windows\n"
            "files execute. Successful installs normally remove disposable sources unless\n"
            "--keep-source is set."
        ),
        formatter_class=RawDescriptionHelpFormatter,
        epilog=(
            "Examples (replace paths and repository metadata):\n"
            "  gtr install --no-links ~/Apps/OWNER/REPO/v1.0.0/app.zip\n"
            "  gtr install --untrusted --owner OWNER --repo REPO --tag v1.0.0 ./app.AppImage\n"
            "  gtr install --pipx ~/Apps/OWNER/REPO/v1.0.0/app.whl\n"
            "  gtr install --update --tag v1.0.0 ~/Apps/OWNER/REPO/v2.0.0/app.zip\n\n"
            "Without link flags, new installs prompt for executables only on interactive stdin;\n"
            "non-interactive installs skip links. Explicit links also create user-menu shortcuts.\n"
            "Updates reuse old links where possible and uninstall the old record first;\n"
            "a failed replacement has no automatic rollback. Updates support archives,\n"
            "AppImage, standalone .exe, and pipx, not --venv wheels or system installers."
        ),
    )
    install_parser.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    install_parser.add_argument("-k", "--keep-source", action="store_true", help="keep sources; with --update also keep the old destination")
    install_parser.add_argument("-u", "--untrusted", action="store_true", help="allow sources outside the downloaded layout; requires explicit context (not a sandbox)")
    install_parser.add_argument("-o", "--owner", help="repository owner; required with --untrusted")
    install_parser.add_argument("-r", "--repo", help="repository name; required with --untrusted")
    install_parser.add_argument("-t", "--tag", help="new install tag with --untrusted; old-record selector with --update")
    install_parser.add_argument("--new-tag", help="new source tag; required only with --untrusted --update")
    install_parser.add_argument("--id", help="old install record ID for --update; see gtr list --installed")
    install_parser.add_argument("--update", action="store_true", help="replace an installed record using PATH as the new source")
    install_parser.add_argument("--venv", metavar="PATH", help="existing venv root containing pyvenv.cfg for wheels; unavailable with --update")
    install_parser.add_argument("--pipx", action="store_true", help="install a Python app asset with pipx")
    install_parser.add_argument("--name", help="pipx suffix name for --pipx installs")
    link_group = install_parser.add_mutually_exclusive_group()
    link_group.add_argument("-l", "--link", action="append", metavar="NAME:PATH", help="name a launcher for an installed executable; repeatable, skips auto-detection")
    link_group.add_argument("--no-links", action="store_true", help="skip command links and user-menu shortcuts")
    install_parser.add_argument("path", metavar="PATH", help="local asset path, not a URL; default: APP_DIR/owner/repo/tag/filename")
    install_parser.set_defaults(func=_install)

    uninstall_parser = subparsers.add_parser(
        "uninstall", help="Remove an installed app and its metadata",
        description="Remove recorded launchers, metadata, and normally the whole repo/tag directory; "
        "attempt pipx uninstall when recorded. Windows system installers require manual system uninstall.",
        epilog="Example: gtr uninstall OWNER/REPO --tag v1.0.0. "
        "Ambiguity prompts on interactive stdin; otherwise select with --tag and/or --id.",
    )
    uninstall_parser.add_argument(
        "--yaml",
        action="store_true",
        default=SUPPRESS,
        help="print structured YAML output",
    )
    uninstall_parser.add_argument("-k", "--keep-source", action="store_true", help="keep destination files; still remove launchers, metadata, and pipx apps")
    uninstall_parser.add_argument("--tag", help="select an installed tag; must also match --id if supplied")
    uninstall_parser.add_argument("--id", help="select an install record ID; see gtr list --installed")
    uninstall_parser.add_argument("name", metavar="NAME", help="exact owner/repo or a unique repository name")
    uninstall_parser.set_defaults(func=_uninstall)

    list_parser = subparsers.add_parser(
        "list", help="Show downloaded and installed apps",
        description="Show apps grouped by owner, repository, and tag. Starred rows are installed records. "
        "Missing APP_DIR or metadata is an empty result.",
        epilog="Examples: gtr list; gtr list --installed --yaml",
    )
    list_parser.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    list_parser.add_argument("-i", "--installed", action="store_true", help="show metadata-installed records only, including missing destinations")
    list_parser.set_defaults(func=_list_apps)

    ensurepath = subparsers.add_parser(
        "ensurepath", help="Add APP_DIR/bin to your user PATH",
        description="Create APP_DIR/bin and add it to the user PATH if missing. "
        "Updates shell startup files on POSIX or the user registry/PowerShell profile on Windows.",
        epilog="Open a new shell after changes. Example: gtr ensurepath",
    )
    ensurepath.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    ensurepath.set_defaults(func=_ensure_path)

    config = subparsers.add_parser(
        "config", help="Edit the user configuration",
        description="Open the user configuration file (on Linux, ~/.config/gtr/conf.yaml) in Confease's "
        "embedded terminal editor. A missing file opens with the built-in defaults as comments. "
        "Configure APP_DIR and github.token here; malformed files can be repaired.",
        epilog="F2/F3 validates and saves; Ctrl-Q cancels without changes. An interactive terminal is required. "
        "Example: gtr config. --yaml reports the config path, not configuration values.",
    )
    config.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    config.set_defaults(func=_config)

    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
        args.func(args)
    except KeyboardInterrupt:
        parser.exit(130, "gtr: interrupted\n")
    except Exception as error:  # noqa: BLE001
        # The CLI owns presentation; library callers still receive the original exceptions.
        message = str(error) or type(error).__name__
        notes = getattr(error, "__notes__", ())
        parser.exit(1, "\n".join((f"gtr: error: {message}", *notes)) + "\n")


if __name__ == "__main__":
    main()
