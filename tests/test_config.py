from pathlib import Path

from gtr.config import CustomRepoConfig, GtrConfig, ProviderConfig, load_config


def test_load_config_defaults() -> None:
    config = load_config({})

    assert config == GtrConfig(app_dir=Path("~/Apps").expanduser())
    assert config.token_for("github") is None


def test_load_config_expands_app_dir_and_tokens() -> None:
    config = load_config(
        {
            "APP_DIR": "~/Tools",
            "github": {"token": "gh-token"},
            "gitlab": {"token": "gl-token"},
            "gitea": {"token": ""},
        }
    )

    assert config.app_dir == Path("~/Tools").expanduser()
    assert config.github == ProviderConfig(token="gh-token")
    assert config.token_for("github") == "gh-token"
    assert config.token_for("gitlab") == "gl-token"
    assert config.token_for("gitea") is None
    assert config.token_for("unknown") is None


def test_load_config_reads_lowercase_app_dir() -> None:
    config = load_config({"app_dir": "~/LocalApps"})

    assert config.app_dir == Path("~/LocalApps").expanduser()


def test_load_config_custom_repos_from_mapping() -> None:
    config = load_config(
        {
            "custom_repos": {
                "internal": {
                    "url": "https://git.example.test",
                    "provider": "gitea",
                },
                "incomplete": {"url": "https://missing-provider.test"},
            }
        }
    )

    assert config.custom_repos == (
        CustomRepoConfig(
            name="internal",
            url="https://git.example.test",
            provider="gitea",
        ),
    )
