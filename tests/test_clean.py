"""gitnest clean: deleting downloads that no installed version uses."""

from __future__ import annotations

import io
import types
from pathlib import Path

import pytest
import yaml

from gitnest import __main__ as cli
from gitnest import clean_downloads, plan_clean, remotes, ui, utils
from gitnest.metadata import match_repo_key, resolve_repo_key


class _Conf:
    def __init__(self, app_dir: Path, **values: object) -> None:
        self.app_dir = app_dir
        self.values = values
        self._entries = [types.SimpleNamespace(key=key) for key in values]

    def get(self, key: str) -> object:
        if key == "APP_DIR":
            return self.app_dir
        return self.values.get(key)


@pytest.fixture
def app_dir(monkeypatch, tmp_path) -> Path:
    app_dir = tmp_path / "apps"
    app_dir.mkdir()
    conf = _Conf(app_dir, **{"corp.url": "https://ghe.example.com", "corp.provider": "github"})
    monkeypatch.setattr(remotes, "CONF", conf)
    monkeypatch.setattr(utils, "CONF", _Conf(app_dir))
    return app_dir


def _download(app_dir: Path, key: str, tag: str, files: dict[str, bytes] | None = None) -> Path:
    provider, *owner, repo = key.split("/")
    tag_path = app_dir.joinpath(provider, "~".join(owner), repo, tag)
    tag_path.mkdir(parents=True, exist_ok=True)
    for name, content in (files or {"tool.tar.gz": b"x" * 100}).items():
        tag_path.joinpath(name).parent.mkdir(parents=True, exist_ok=True)
        tag_path.joinpath(name).write_bytes(content)
    return tag_path


def _record(app_dir: Path, key: str, tag: str, *, active: bool = False) -> Path:
    destination = _download(app_dir, key, tag, {"bin/tool": b"run"})
    provider, *owner, repo = key.split("/")
    metadata_path = app_dir / "installs.yaml"
    metadata = yaml.safe_load(metadata_path.read_text()) if metadata_path.exists() else {"version": 2, "repos": {}}
    repo_data = metadata["repos"].setdefault(key, {"provider": provider, "owner": "/".join(owner), "repo": repo, "installs": []})
    repo_data["installs"].append(
        {
            "id": f"{tag}-id",
            "status": "installed",
            "tag": tag,
            "installed_at": "2026-07-06T00:00:00+00:00",
            "destination": str(destination),
            "kind": "archive",
            "link_paths": [str(app_dir / "bin" / "tool")] if active else [],
        }
    )
    metadata_path.write_text(yaml.safe_dump(metadata, sort_keys=False))
    return destination


def _paths(info) -> list[Path]:
    return [item.path for item in info.paths]


# --- name resolution ----------------------------------------------------------------


def test_match_repo_key_uses_whole_trailing_segments() -> None:
    keys = ["github/sharkdp/fd", "direct/acme/tools/cli"]

    assert match_repo_key(keys, "fd") == "github/sharkdp/fd"
    assert match_repo_key(keys, "tools/cli") == "direct/acme/tools/cli"
    assert match_repo_key(keys, "github/sharkdp/fd") == "github/sharkdp/fd"
    with pytest.raises(ValueError, match="No downloaded repo matches: ols/cli"):
        match_repo_key(keys, "ols/cli", kind="downloaded repo")


def test_match_repo_key_lists_ambiguous_matches() -> None:
    with pytest.raises(ValueError, match="ambiguous: tool. Matches: corp/o/tool, github/o/tool"):
        match_repo_key(["github/o/tool", "corp/o/tool", "github/o/tool"], "tool")


def test_resolve_repo_key_keeps_its_messages() -> None:
    data = {"repos": {"github/o/tool": {"installs": []}}}

    assert resolve_repo_key(data, "tool") == "github/o/tool"
    with pytest.raises(ValueError, match="No installed repo matches: other"):
        resolve_repo_key(data, "other")


# --- planning -----------------------------------------------------------------------


def test_never_installed_download_is_planned_and_installed_versions_are_kept(app_dir) -> None:
    unused = _download(app_dir, "github/sharkdp/fd", "v10.2.0")
    _record(app_dir, "github/sharkdp/fd", "v9.0.0", active=True)
    _record(app_dir, "github/sharkdp/fd", "v8.0.0")

    info = plan_clean()

    assert info.dry_run is True
    assert _paths(info) == [unused]
    assert info.paths[0].size == 100
    assert info.freed == 0


def test_partial_downloads_inside_installed_versions_are_planned_alone(app_dir) -> None:
    installed = _record(app_dir, "github/sharkdp/fd", "v9.0.0")
    partial = installed / "fd-v9.0.0.tar.gz.part"
    partial.write_bytes(b"12345")

    assert _paths(plan_clean()) == [partial]
    assert plan_clean().paths[0].size == 5


def test_foreign_directories_are_ignored(app_dir) -> None:
    foreign = app_dir / "ventoy" / "ventoy-1.1.18"
    foreign.mkdir(parents=True)
    (foreign / "ventoy.img").write_bytes(b"img")

    info = plan_clean()

    assert info.paths == ()
    assert info.notes == ("Nothing to clean.",)


def test_scope_by_name_and_tag(app_dir) -> None:
    fd_old = _download(app_dir, "github/sharkdp/fd", "v9.0.0")
    fd_new = _download(app_dir, "github/sharkdp/fd", "v10.0.0")
    _download(app_dir, "github/astral-sh/uv", "0.5.0")

    assert _paths(plan_clean("fd")) == [fd_new, fd_old]
    assert _paths(plan_clean("sharkdp/fd", tag="v9.0.0")) == [fd_old]
    assert _paths(plan_clean("fd", tag="v1.0.0")) == []


def test_tags_with_slashes_use_their_directory_name(app_dir) -> None:
    tag_path = _download(app_dir, "github/o/tool", "cli-v1.0")

    assert _paths(plan_clean("tool", tag="cli/v1.0")) == [tag_path]


def test_names_of_never_installed_and_nested_apps(app_dir) -> None:
    nested = _download(app_dir, "direct/acme/tools/cli", "1.0")

    assert _paths(plan_clean("tools/cli")) == [nested]


def test_installed_app_without_downloads_has_nothing_to_clean(app_dir) -> None:
    _record(app_dir, "github/o/tool", "v1")

    assert plan_clean("tool").paths == ()


@pytest.mark.parametrize(
    ("name", "tag", "message"),
    [
        ("tool", None, "ambiguous: tool. Matches: corp/o/tool, github/o/tool"),
        ("nothing", None, "No downloaded or installed repo matches: nothing"),
        (None, "v1", "--tag needs NAME"),
    ],
)
def test_invalid_scopes(app_dir, name, tag, message) -> None:
    _download(app_dir, "github/o/tool", "v1")
    _download(app_dir, "corp/o/tool", "v1")

    with pytest.raises(ValueError, match=message):
        plan_clean(name, tag=tag)


# --- cleaning -----------------------------------------------------------------------


def test_clean_deletes_unused_downloads_and_prunes_empty_parents(app_dir) -> None:
    only = _download(app_dir, "github/o/tool", "v1")
    _download(app_dir, "github/other/app", "v2")
    kept_owner = _record(app_dir, "github/other/app", "v1")

    info = clean_downloads("tool", yes=True)

    assert (_paths(info), info.freed, info.dry_run) == ([only], 100, False)
    assert not (app_dir / "github" / "o").exists()
    assert (app_dir / "github").is_dir()  # still holds github/other
    assert kept_owner.is_dir()


def test_clean_removes_the_provider_directory_when_it_becomes_empty(app_dir) -> None:
    _download(app_dir, "corp/o/tool", "v1")

    clean_downloads(yes=True)

    assert not (app_dir / "corp").exists()
    assert app_dir.is_dir()


def test_clean_deletes_partial_downloads_and_keeps_the_installed_version(app_dir) -> None:
    installed = _record(app_dir, "github/o/tool", "v1", active=True)
    partial = installed / "tool.tar.gz.part"
    partial.write_bytes(b"123")

    info = clean_downloads(yes=True)

    assert (_paths(info), info.freed) == ([partial], 3)
    assert (installed / "bin" / "tool").is_file()


def test_dry_run_deletes_nothing(app_dir) -> None:
    unused = _download(app_dir, "github/o/tool", "v1")

    info = clean_downloads(dry_run=True)

    assert (info.dry_run, _paths(info), info.freed) == (True, [unused], 0)
    assert unused.is_dir()


def test_without_yes_nothing_is_deleted(app_dir) -> None:
    unused = _download(app_dir, "github/o/tool", "v1")

    with pytest.raises(ValueError, match=r"would delete 1 path\(s\). Pass -y/--yes"):
        clean_downloads()

    assert unused.is_dir()


def test_nothing_to_clean_needs_no_yes(app_dir) -> None:
    _record(app_dir, "github/o/tool", "v1")

    info = clean_downloads()

    assert (info.paths, info.notes) == ((), ("Nothing to clean.",))


def test_a_directory_claimed_after_planning_is_kept(app_dir, monkeypatch) -> None:
    unused = _download(app_dir, "github/o/tool", "v1")
    real_plan = utils.plan_clean

    def plan_then_install(name=None, *, tag=None):
        plan = real_plan(name, tag=tag)
        _record(app_dir, "github/o/tool", "v1")
        return plan

    monkeypatch.setattr(utils, "plan_clean", plan_then_install)

    info = clean_downloads(yes=True)

    assert info.paths == ()
    assert info.notes == (f"Kept {unused}: an installed version uses it now.",)
    assert unused.is_dir()


def test_records_are_never_changed(app_dir) -> None:
    _record(app_dir, "github/o/tool", "v1")
    _download(app_dir, "github/o/tool", "v2")
    before = (app_dir / "installs.yaml").read_text()

    clean_downloads(yes=True)

    assert (app_dir / "installs.yaml").read_text() == before


# --- CLI ----------------------------------------------------------------------------

SUCCESS = "[+]"
INFO = "[*]"


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_cli_without_a_terminal_needs_yes(app_dir, capsys) -> None:
    unused = _download(app_dir, "github/o/tool", "v1")

    with pytest.raises(SystemExit) as exc:
        cli.main(["clean", "--yaml"])

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Pass -y/--yes" in captured.err
    assert unused.is_dir()


def test_cli_asks_on_a_terminal(app_dir, capsys, monkeypatch) -> None:
    unused = _download(app_dir, "github/o/tool", "v1")
    monkeypatch.setattr("sys.stdin", _TTY("n\n"))

    with pytest.raises(SystemExit) as exc:
        cli.main(["clean"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert f"100 B  {unused}" in err
    assert "100 B  total, 1 path(s)" in err
    assert "Delete these unused downloads? [y/N]" in err
    assert "Clean cancelled; nothing was deleted" in err
    assert unused.is_dir()

    monkeypatch.setattr("sys.stdin", _TTY("y\n"))
    cli.main(["clean"])

    err = capsys.readouterr().err
    assert f"{INFO} Deleted {unused} (100 B)" in err
    assert f"{SUCCESS} Freed 100 B in 1 path(s)" in err
    assert not unused.exists()


def test_cli_yes_prints_the_yaml_report(app_dir, capsys) -> None:
    unused = _download(app_dir, "github/o/tool", "v1", {"tool.tar.gz": b"x" * 4096})

    cli.main(["clean", "--yaml", "-y", "tool"])

    payload = yaml.safe_load(capsys.readouterr().out)
    assert payload["dry_run"] is False
    assert payload["paths"] == [{"path": str(unused), "size": 4096}]
    assert payload["freed"] == 4096


def test_cli_dry_run_lists_on_stdout_without_a_terminal(app_dir, capsys) -> None:
    unused = _download(app_dir, "github/o/tool", "v1")

    cli.main(["clean", "--dry-run"])

    captured = capsys.readouterr()
    assert captured.out.splitlines()[0] == "Would delete:"
    assert f"100 B  {unused}" in captured.out
    assert captured.err == ""
    assert unused.is_dir()


def test_cli_nothing_to_clean(app_dir, capsys) -> None:
    cli.main(["clean"])

    assert capsys.readouterr().err == f"{INFO} Nothing to clean.\n"


def test_cli_tag_needs_a_name(app_dir, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["clean", "--tag", "v1"])

    assert exc.value.code == 1
    assert "--tag needs NAME" in capsys.readouterr().err


def test_format_size() -> None:
    assert [ui.format_size(size) for size in (0, 1023, 1024, 5 * 1024**2, 3 * 1024**3)] == [
        "0 B", "1023 B", "1.0 KiB", "5.0 MiB", "3.0 GiB",
    ]
