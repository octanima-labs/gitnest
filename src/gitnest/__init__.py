"""Grab the release. Give it a home.

gitnest downloads release assets from GitHub, GitLab, and their self-hosted instances,
picks the right file for the machine, installs it under ``APP_DIR`` with launchers on
PATH, and keeps several versions side by side to switch, update, or uninstall later.

This package re-exports the library API:

- Repositories and releases: :class:`Github`, :class:`Gitlab`, :class:`Remote`
  (URL and release-target parsing), and the models :class:`ReleaseInfo`,
  :class:`AssetInfo`, :class:`TagInfo`, :class:`CommitInfo`, :class:`DownloadInfo`.
- App management: :func:`install_from_url`, :func:`install`, :func:`update`,
  :func:`switch`, :func:`uninstall`, :func:`list_apps`, :func:`plan_clean`,
  :func:`clean_downloads`, :func:`ensure_path`, and their result dataclasses.
- Platform detection: :class:`Platform`, :func:`detect_platform`.

Library calls never prompt; gitnest logs through :mod:`logging` (``gitnest`` logger),
silent until the caller configures logging.

Example::

    import gitnest

    gitnest.install_from_url("github/sharkdp/fd")
    for provider in gitnest.list_apps(installed=True).providers:
        print(provider.name)
"""

import logging

from .config import CONF
from .platforms import Platform, SelectionInputs, detect_platform
from .remotes import (
    AssetInfo,
    AssetResolution,
    CommitInfo,
    CommitTarget,
    DownloadInfo,
    Github,
    Gitlab,
    ProviderInfo,
    ReleaseInfo,
    ReleaseRemote,
    Remote,
    RemoteURLTarget,
    TagInfo,
)
from .utils import (
    AppListInfo,
    CleanInfo,
    CleanPath,
    DownloadInstallInfo,
    EnsurePathInfo,
    HandoffInfo,
    InstalledProgram,
    InstallFailedError,
    InstallInfo,
    InstallSource,
    LaunchersChooser,
    LinkSpec,
    ListItemInfo,
    OwnerListInfo,
    ProviderListInfo,
    RemovedVersionInfo,
    RepoListInfo,
    SwitchInfo,
    TagListInfo,
    UninstallInfo,
    UpdateInfo,
    ask_launchers,
    check_install_options,
    check_install_source,
    clean_downloads,
    confirm_system_package,
    confirm_windows_installer,
    ensure_path,
    install,
    install_from_url,
    installed_versions,
    list_apps,
    plan_clean,
    resolution_names,
    resolve_install_url,
    switch,
    uninstall,
    update,
)

# Library callers see no gitnest messages unless they configure logging; the CLI configures it in gitnest.ui.
logging.getLogger(__name__).addHandler(logging.NullHandler())

YAML_SCHEMA = 2
"""Schema number of every CLI ``--yaml`` document, reported by ``gitnest --yaml --version``.

Fields documented for a schema keep their name, nesting, type, and meaning. Adding
fields keeps the number; renaming, removing, retyping, or changing the meaning of a
documented field raises it, and that release is marked as breaking in the changelog.
"""

__all__ = [
    "AssetInfo",
    "AssetResolution",
    "AppListInfo",
    "CONF",
    "CleanInfo",
    "CleanPath",
    "CommitInfo",
    "CommitTarget",
    "DownloadInfo",
    "DownloadInstallInfo",
    "EnsurePathInfo",
    "Github",
    "Gitlab",
    "ProviderInfo",
    "HandoffInfo",
    "InstallFailedError",
    "InstallInfo",
    "InstallSource",
    "InstalledProgram",
    "LaunchersChooser",
    "LinkSpec",
    "ListItemInfo",
    "OwnerListInfo",
    "Platform",
    "ProviderListInfo",
    "RemovedVersionInfo",
    "RepoListInfo",
    "ReleaseInfo",
    "ReleaseRemote",
    "Remote",
    "RemoteURLTarget",
    "SelectionInputs",
    "SwitchInfo",
    "TagInfo",
    "TagListInfo",
    "UninstallInfo",
    "UpdateInfo",
    "YAML_SCHEMA",
    "ask_launchers",
    "check_install_options",
    "check_install_source",
    "clean_downloads",
    "confirm_system_package",
    "confirm_windows_installer",
    "detect_platform",
    "ensure_path",
    "install",
    "install_from_url",
    "installed_versions",
    "list_apps",
    "plan_clean",
    "resolution_names",
    "resolve_install_url",
    "switch",
    "uninstall",
    "update",
]
