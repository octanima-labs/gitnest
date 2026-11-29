from __future__ import annotations

import runpy
from types import SimpleNamespace

import pytest

from gtr import __main__ as cli
from gtr import config


@pytest.fixture
def user_config(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path / ".config" / "gtr" / "conf.yaml"


def _fresh_conf():
    return runpy.run_path(config.__file__)["CONF"]


def test_defaults_load_without_creating_user_file(user_config) -> None:
    conf = _fresh_conf()

    assert conf.get("APP_DIR") == "~/Apps"
    assert conf.get("github.token") is None
    assert conf.get("gitlab.token") is None
    assert conf.get("gitea.token") is None
    assert conf.get("custom_repo.provider") == "gitea"
    assert not user_config.parent.exists()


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
    assert "Track GitHub commits" in capsys.readouterr().out
    assert user_config.read_text() == "github: [\n"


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

    assert seen == [invalid if existing else ""]
    assert "edited:" not in capsys.readouterr().out
    if outcome == "accepted":
        assert user_config.read_text() == replacement
        assert conf.get("APP_DIR") == "/repaired/apps"
    elif existing:
        assert user_config.read_text() == invalid
    else:
        assert not user_config.parent.exists()
