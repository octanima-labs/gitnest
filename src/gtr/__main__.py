from __future__ import annotations

import csv
from argparse import SUPPRESS, ArgumentParser, Namespace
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
    user_only: bool
    edited: bool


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
        print("Updated config")
    else:
        print(f"Updated config: {info.path}")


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
    user_only = False
    CONF.edit_file(user_only=user_only)
    config_path = getattr(CONF, "_path", None)
    path = Path(config_path).expanduser() if config_path is not None else None
    _print_config_edit(
        ConfigEditInfo(path=path, user_only=user_only, edited=True),
        yaml_output=args.yaml,
    )


def _add_repo_args(parser: ArgumentParser) -> None:
    parser.add_argument("--owner")
    parser.add_argument("--repo")
    parser.add_argument("--url", help="derive provider, owner, repo, and optional tag from URL")


def _parser() -> ArgumentParser:
    parser = ArgumentParser(prog="gtr")
    parser.add_argument("--yaml", action="store_true", help="print structured YAML output")
    subparsers = parser.add_subparsers(dest="command", required=True)

    track = subparsers.add_parser("track")
    track.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    track.add_argument("--owner")
    track.add_argument("--repo")
    track.add_argument("--url", help="track one commit URL")
    track.add_argument("--output", help="write tracked commits to a CSV file")
    track.add_argument("commits", nargs="*")
    track.set_defaults(func=_track)

    tag = subparsers.add_parser("tag")
    tag.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    tag_subparsers = tag.add_subparsers(dest="tag_command", required=True)
    tag_list = tag_subparsers.add_parser("list")
    _add_repo_args(tag_list)
    tag_list.set_defaults(func=_tag)
    tag_latest = tag_subparsers.add_parser("latest")
    _add_repo_args(tag_latest)
    tag_latest.set_defaults(func=_tag)
    tag_get = tag_subparsers.add_parser("get")
    _add_repo_args(tag_get)
    tag_get.add_argument("tag", nargs="?")
    tag_get.set_defaults(func=_tag)

    release = subparsers.add_parser("release")
    release.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    release_subparsers = release.add_subparsers(dest="release_command", required=True)
    release_list = release_subparsers.add_parser("list")
    _add_repo_args(release_list)
    release_list.set_defaults(func=_release)
    release_latest = release_subparsers.add_parser("latest")
    _add_repo_args(release_latest)
    release_latest.set_defaults(func=_release)
    release_get = release_subparsers.add_parser("get")
    _add_repo_args(release_get)
    release_get.add_argument("tag", nargs="?")
    release_get.set_defaults(func=_release)

    download = subparsers.add_parser("download")
    download.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    _add_repo_args(download)
    download.add_argument("--tag")
    download.add_argument("--ext")
    download.set_defaults(func=_download)

    install_parser = subparsers.add_parser("install")
    install_parser.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    install_parser.add_argument("-k", "--keep-source", action="store_true")
    install_parser.add_argument("-u", "--untrusted", action="store_true")
    install_parser.add_argument("-o", "--owner")
    install_parser.add_argument("-r", "--repo")
    install_parser.add_argument("-t", "--tag")
    install_parser.add_argument("--new-tag")
    install_parser.add_argument("--id")
    install_parser.add_argument("--update", action="store_true")
    install_parser.add_argument("--venv", help="virtual environment root for Python wheel installs")
    install_parser.add_argument("--pipx", action="store_true", help="install a Python app asset with pipx")
    install_parser.add_argument("--name", help="pipx suffix name for --pipx installs")
    link_group = install_parser.add_mutually_exclusive_group()
    link_group.add_argument("-l", "--link", action="append")
    link_group.add_argument("--no-links", action="store_true")
    install_parser.add_argument("path")
    install_parser.set_defaults(func=_install)

    uninstall_parser = subparsers.add_parser("uninstall")
    uninstall_parser.add_argument(
        "--yaml",
        action="store_true",
        default=SUPPRESS,
        help="print structured YAML output",
    )
    uninstall_parser.add_argument("-k", "--keep-source", action="store_true")
    uninstall_parser.add_argument("--tag")
    uninstall_parser.add_argument("--id")
    uninstall_parser.add_argument("name")
    uninstall_parser.set_defaults(func=_uninstall)

    list_parser = subparsers.add_parser("list")
    list_parser.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    list_parser.add_argument("-i", "--installed", action="store_true")
    list_parser.set_defaults(func=_list_apps)

    ensurepath = subparsers.add_parser("ensurepath")
    ensurepath.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    ensurepath.set_defaults(func=_ensure_path)

    config = subparsers.add_parser("config")
    config.add_argument("--yaml", action="store_true", default=SUPPRESS, help="print structured YAML output")
    config.set_defaults(func=_config)

    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
