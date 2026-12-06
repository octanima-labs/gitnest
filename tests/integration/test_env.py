"""User environment: launcher directory on PATH, config errors, and custom providers."""

from __future__ import annotations

from conftest import (
    BIN_DIR,
    CONF_FILE,
    HOME,
    conf,
    gitnest,
    gitnest_yaml,
    run,
    write_conf,
)


def test_ensurepath_is_idempotent() -> None:
    first = gitnest_yaml("ensurepath")
    assert (first["changed"], first["method"], first["modified_path"]) == (True, "shell_file", str(HOME / ".bashrc"))
    assert BIN_DIR.is_dir()
    second = gitnest_yaml("ensurepath")
    assert (second["changed"], second["already_configured"]) == (False, True)
    assert (HOME / ".bashrc").read_text().count(str(BIN_DIR)) == 1
    path = run("bash", "-ic", "echo $PATH").stdout.strip()
    assert str(BIN_DIR) in path.split(":")


def test_malformed_config_names_the_file() -> None:
    CONF_FILE.write_text("github: [unclosed\n")
    try:
        result = gitnest("download", "--dry-run", "github/sharkdp/fd/v10.5.2", expect=1)
    finally:
        write_conf()
    assert str(CONF_FILE) in result.stderr


def test_help_works_with_a_malformed_config() -> None:
    CONF_FILE.write_text("github: [unclosed\n")
    try:
        assert "usage: gitnest" in gitnest("--help").stdout
    finally:
        write_conf()


def test_custom_github_provider_queries_its_enterprise_api() -> None:
    with conf({"corp": {"url": "https://git.example.org", "provider": "github"}}):
        result = gitnest("download", "--dry-run", "corp/team/app/v1", expect=1)
    # The instance does not exist; reaching for its API proves the provider is operable.
    assert "git.example.org" in result.stderr
    assert "/api/v3/repos/team/app/releases/tags/v1" in result.stderr


def test_custom_provider_of_an_unimplemented_type_is_not_operable() -> None:
    with conf({"corp": {"url": "https://git.example.org", "provider": "gitea"}}):
        result = gitnest("download", "--dry-run", "corp/team/app/v1", expect=1)
    assert "not implemented for provider: corp" in result.stderr


def test_custom_gitlab_provider_queries_its_api() -> None:
    with conf({"corp": {"url": "https://git.example.org/forge", "provider": "gitlab"}}):
        result = gitnest("download", "--dry-run", "corp/team/app/v1", expect=1)
    # The instance does not exist; reaching for its API proves the provider is operable.
    assert "git.example.org" in result.stderr
    assert "/forge/api/v4/projects/team%2Fapp/releases/v1" in result.stderr


def test_custom_provider_type_is_validated() -> None:
    with conf({"corp": {"url": "https://git.example.org", "provider": "bitbucket"}}):
        result = gitnest("download", "--dry-run", "corp/team/app/v1", expect=1)
    assert "'corp'" in result.stderr
    assert "github, gitlab, gitea" in result.stderr


def test_unknown_host_shows_the_provider_entry_to_add() -> None:
    result = gitnest("download", "--dry-run", "https://gitlab.gnome.org/GNOME/gtk", expect=1)
    assert "No provider is configured for host gitlab.gnome.org" in result.stderr
    assert "url: https://gitlab.gnome.org" in result.stderr
    assert "provider: gitlab" in result.stderr
