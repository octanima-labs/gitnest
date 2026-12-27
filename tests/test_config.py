from __future__ import annotations

import runpy
from types import SimpleNamespace

import pytest
import yaml

from gitnest import __main__ as cli
from gitnest import config

DEFAULTS = {
    "APP_DIR": "~/.gitnest",
    "BIN_DIR": None,
    "KEEP_VERSIONS": 3,
    "REQUIRE_DIGEST": False,
    "github": {"token": None},
    "gitlab": {"token": None},
    "gitea": {"token": None},
    "assets": {
        "linux": {"preferred_extensions": [], "preferred_variants": []},
        "windows": {"preferred_extensions": [], "preferred_variants": ["msvc"]},
        "macos": {"preferred_extensions": [], "preferred_variants": []},
    },
}


@pytest.fixture
def system_config(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(tmp_path / "etc-xdg"))
    return tmp_path / "etc-xdg" / "gitnest" / "conf.yaml"


@pytest.fixture
def user_config(monkeypatch, tmp_path, system_config):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    return tmp_path / ".config" / "gitnest" / "conf.yaml"


def _fresh_conf():
    return runpy.run_path(config.__file__)["CONF"]


def test_defaults_load_without_creating_user_file(user_config, system_config) -> None:
    conf = _fresh_conf()

    assert conf.get("APP_DIR") == "~/.gitnest"
    assert conf.get("github.token") is None
    assert conf.get("gitlab.token") is None
    assert conf.get("gitea.token") is None
    assert conf.get("custom_repo.provider") is None
    assert conf.app == "gitnest"
    assert conf.path == user_config
    assert conf.system_paths == (system_config,)
    assert not user_config.parent.exists()


def test_system_values_apply_below_user_values(user_config, system_config) -> None:
    system_config.parent.mkdir(parents=True)
    system_config.write_text("APP_DIR: /opt/apps\ngithub:\n  token: site-token\n")
    user_config.parent.mkdir(parents=True)
    user_config.write_text("github:\n  token: user-token\n")

    conf = _fresh_conf()

    assert conf.get("APP_DIR") == "/opt/apps"
    assert conf.get("github.token") == "user-token"


def test_existing_user_values_override_defaults(user_config) -> None:
    user_config.parent.mkdir(parents=True)
    content = "APP_DIR: /custom/apps\ngithub:\n  token: example-token\n"
    user_config.write_text(content)

    conf = _fresh_conf()

    assert conf.get("APP_DIR") == "/custom/apps"
    assert conf.get("github.token") == "example-token"
    assert conf.get("gitlab.token") is None
    assert user_config.read_text() == content


def test_help_works_with_malformed_configuration(user_config, monkeypatch, capsys) -> None:
    user_config.parent.mkdir(parents=True)
    user_config.write_text("github: [\n")
    monkeypatch.setattr(cli, "CONF", _fresh_conf())

    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])

    assert exc.value.code == 0
    assert "Install apps from GitHub and GitLab releases" in capsys.readouterr().out
    assert user_config.read_text() == "github: [\n"


def test_accepting_unchanged_defaults_buffer_keeps_runtime_defaults(user_config) -> None:
    conf = _fresh_conf()
    conf.editor = SimpleNamespace(edit=lambda text, **kwargs: SimpleNamespace(outcome="accepted", text=text))

    conf.edit_file()

    assert user_config.read_text().startswith("# Built-in defaults.")
    assert yaml.safe_load(user_config.read_text()) is None
    assert conf.get("APP_DIR") == "~/.gitnest"
    assert conf.get("github.token") is None


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("outcome", ["accepted", "cancelled"])
def test_config_editor_can_create_repair_or_cancel(
    user_config, monkeypatch, capsys, existing, outcome,
) -> None:
    invalid = "github: [\n"
    if existing:
        user_config.parent.mkdir(parents=True)
        user_config.write_text(invalid)
    conf = _fresh_conf()
    replacement = "APP_DIR: /repaired/apps\n"
    seen = []

    def edit(text, **kwargs):
        seen.append(text)
        return SimpleNamespace(outcome=outcome, text=replacement if outcome == "accepted" else None)

    conf.editor = SimpleNamespace(edit=edit)
    monkeypatch.setattr(cli, "CONF", conf)

    cli.main(["config", "--yaml"])

    if existing:
        assert seen == [invalid]
    else:
        assert seen[0].startswith("# Built-in defaults.")
        uncommented = "\n".join(line.removeprefix("# ") for line in seen[0].splitlines()[1:])
        assert yaml.safe_load(uncommented) == DEFAULTS
    assert "edited:" not in capsys.readouterr().out
    if outcome == "accepted":
        assert user_config.read_text() == replacement
        assert conf.get("APP_DIR") == "/repaired/apps"
    elif existing:
        assert user_config.read_text() == invalid
    else:
        assert not user_config.parent.exists()


def test_asset_preference_defaults(user_config) -> None:
    from gitnest.platforms import AssetPreferences
    from gitnest.preferences import load_preferences

    conf = _fresh_conf()

    assert load_preferences("linux", conf) == AssetPreferences()
    assert load_preferences("windows", conf) == AssetPreferences(variants=("msvc",))


def test_asset_preferences_from_user_file_replace_default_lists(user_config) -> None:
    from gitnest.platforms import AssetPreferences
    from gitnest.preferences import load_preferences

    user_config.parent.mkdir(parents=True)
    user_config.write_text(
        "assets:\n"
        "  linux:\n"
        "    preferred_extensions: [.AppImage, TAR.GZ]\n"
        "  windows:\n"
        "    preferred_variants: []\n"
    )
    conf = _fresh_conf()

    assert load_preferences("linux", conf) == AssetPreferences(extensions=(".appimage", ".tar.gz"))
    assert load_preferences("windows", conf) == AssetPreferences()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("assets:\n  debian:\n    preferred_extensions: [.deb]\n", "assets.debian"),
        ("assets:\n  linux:\n    prefered_extensions: [.deb]\n", "assets.linux.prefered_extensions"),
        ("assets:\n  linux:\n    preferred_extensions: .deb\n", "assets.linux.preferred_extensions must be a list"),
        ("assets:\n  linux:\n    preferred_variants: ['']\n", "non-empty strings"),
    ],
)
def test_invalid_asset_preferences_name_the_key(user_config, content, message) -> None:
    from gitnest.preferences import load_preferences

    user_config.parent.mkdir(parents=True)
    user_config.write_text(content)
    conf = _fresh_conf()

    with pytest.raises(ValueError, match=message) as exc:
        load_preferences("linux", conf)
    if "debian" in content:
        assert "linux, windows, macos" in str(exc.value)


def test_app_dir_defaults_to_home_gitnest(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    assert config.app_dir(SimpleNamespace(get=lambda key: None)) == tmp_path.joinpath(".gitnest")
    assert config.app_dir(SimpleNamespace(get=lambda key: "~/Apps")) == tmp_path.joinpath("Apps")


@pytest.mark.parametrize(
    ("bin_dir", "xdg_bin_home", "expected"),
    [
        (None, None, ("home", ".local", "bin")),
        (None, "xdg-bin", ("xdg-bin",)),
        ("~/tools/bin", "xdg-bin", ("home", "tools", "bin")),
    ],
)
def test_bin_dir_resolution_order(monkeypatch, tmp_path, bin_dir, xdg_bin_home, expected) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if xdg_bin_home is None:
        monkeypatch.delenv("XDG_BIN_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_BIN_HOME", str(tmp_path / xdg_bin_home))
    conf = SimpleNamespace(get=lambda key: bin_dir if key == "BIN_DIR" else None)

    assert config.bin_dir(conf) == tmp_path.joinpath(*expected)


def test_keep_versions_defaults_to_three(user_config) -> None:
    assert config.keep_versions(_fresh_conf()) == 3


@pytest.mark.parametrize(("value", "expected"), [(1, 1), (5, 5), (None, None)])
def test_keep_versions_accepts_positive_numbers_and_null(value, expected) -> None:
    conf = SimpleNamespace(get=lambda key: value if key == "KEEP_VERSIONS" else None)

    assert config.keep_versions(conf) == expected


@pytest.mark.parametrize("value", [0, -2, True, "3", 2.5])
def test_keep_versions_rejects_invalid_values_naming_the_setting(value) -> None:
    conf = SimpleNamespace(get=lambda key: value if key == "KEEP_VERSIONS" else None)

    with pytest.raises(ValueError, match="KEEP_VERSIONS"):
        config.keep_versions(conf)
