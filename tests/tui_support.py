"""Shared setup of the terminal UI tests: an isolated APP_DIR, archives, and install records."""

from __future__ import annotations

import io
import types
import zipfile
from pathlib import Path
from typing import Any

import yaml

from gtr import install, platforms, remotes, switch, utils
from gtr.platforms import Platform

FD = "github/sharkdp/fd"
RIPGREP = "github/BurntSushi/ripgrep"


class Conf:
    """Stand-in for ``CONF`` with APP_DIR and optional values; built-in providers only."""

    def __init__(self, app_dir: Path, **values: object) -> None:
        self.app_dir = app_dir
        self.values = values
        self._entries = [types.SimpleNamespace(key=key) for key in values]

    def get(self, key: str) -> object:
        if key == "APP_DIR":
            return self.app_dir
        return self.values.get(key)


def isolate(monkeypatch: Any, tmp_path: Path) -> Path:
    """Point gtr at ``tmp_path/apps`` with launchers in ``tmp_path/bin``, as a Linux x86_64 host."""
    app_dir = tmp_path / "apps"
    monkeypatch.setattr(remotes, "CONF", Conf(app_dir))
    monkeypatch.setattr(utils, "CONF", Conf(app_dir))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_BIN_HOME", str(tmp_path / "bin"))
    monkeypatch.setattr(utils.sys, "platform", "linux")
    monkeypatch.setattr(platforms, "detect_platform", lambda: Platform("linux", "x86_64", "gnu"))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    return app_dir


def tag_dir(app_dir: Path, repo_key: str, tag: str) -> Path:
    return app_dir.joinpath(*repo_key.split("/"), tag)


def archive(app_dir: Path, repo_key: str, tag: str, executable: str = "bin/tool") -> Path:
    """Write ``APP_DIR/PROVIDER/OWNER/REPO/TAG/app.zip`` holding one executable under ``app/``."""
    path = tag_dir(app_dir, repo_key, tag) / "app.zip"
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as file:
        info = zipfile.ZipInfo(f"app/{executable}")
        info.create_system = 3
        info.external_attr = 0o755 << 16
        file.writestr(info, f"#!/bin/sh\necho {tag}\n")
    return path


def launcher(tmp_path: Path, name: str) -> Path:
    return tmp_path / "bin" / name


def runs(tmp_path: Path, app_dir: Path, name: str, repo_key: str, tag: str) -> bool:
    """Return whether launcher ``name`` runs the ``bin/tool`` of ``repo_key`` ``tag``."""
    return launcher(tmp_path, name).resolve() == tag_dir(app_dir, repo_key, tag) / "bin" / "tool"


def fd_versions(app_dir: Path) -> None:
    """``fd``: v10.2.0 active with launcher ``fd``, v9.0.0 installed, v10.3.0 downloaded only."""
    install(archive(app_dir, FD, "v9.0.0"), links=(("fd", "bin/tool"),))
    install(archive(app_dir, FD, "v10.2.0"))
    switch(FD, "v10.2.0")
    archive(app_dir, FD, "v10.3.0")


def records(app_dir: Path, repo_key: str) -> list[dict[str, Any]]:
    path = app_dir / "installs.yaml"
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text())
    return data["repos"].get(repo_key, {}).get("installs", [])


def add_record(app_dir: Path, repo_key: str, tag: str, kind: str, install_id: str, **fields: Any) -> Path:
    """Append an install record of ``kind`` with an existing destination directory; return it."""
    provider, owner, repo = repo_key.split("/")
    destination = tag_dir(app_dir, repo_key, tag)
    destination.mkdir(parents=True, exist_ok=True)
    path = app_dir / "installs.yaml"
    data = yaml.safe_load(path.read_text()) if path.exists() else {"version": 2, "repos": {}}
    entry = data["repos"].setdefault(repo_key, {"provider": provider, "owner": owner, "repo": repo, "installs": []})
    entry["installs"].append(
        {
            "id": install_id,
            "status": "installed",
            "provider": provider,
            "owner": owner,
            "repo": repo,
            "tag": tag,
            "installed_at": "2026-07-06T00:00:00+00:00",
            "destination": str(destination),
            "kind": kind,
            "link_paths": [],
            "shortcut_paths": [],
            **fields,
        }
    )
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return destination
