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
    InstallInfo,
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
    clean_downloads,
    confirm_system_package,
    ensure_path,
    install,
    install_from_url,
    installed_versions,
    list_apps,
    plan_clean,
    resolve_install_url,
    switch,
    uninstall,
    update,
)

# Library callers see no gtr messages unless they configure logging; the CLI configures it in gtr.ui.
logging.getLogger(__name__).addHandler(logging.NullHandler())

YAML_SCHEMA = 2
"""Schema number of every CLI ``--yaml`` document, reported by ``gtr --yaml --version``.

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
    "InstallInfo",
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
    "clean_downloads",
    "confirm_system_package",
    "detect_platform",
    "ensure_path",
    "install",
    "install_from_url",
    "installed_versions",
    "list_apps",
    "plan_clean",
    "resolve_install_url",
    "switch",
    "uninstall",
    "update",
]
