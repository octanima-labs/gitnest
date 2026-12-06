"""Python wheels from GitHub releases (hatchling-v* tags of pypa/hatch): pipx apps and venv installs."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar

import pytest
import yaml
from conftest import (
    BIN_DIR,
    HATCH,
    HATCHLING_NEW,
    HATCHLING_OLD,
    Result,
    gitnest,
    gitnest_yaml,
    records,
    run,
    tag_dir,
)

def pipx_apps() -> list[str]:
    output = run(sys.executable, "-m", "pipx", "list", "--short").stdout
    return sorted(output.splitlines())


def installed_version(python: Path, package: str) -> str:
    code = f"import importlib.metadata as m; print(m.version({package!r}))"
    return run(python, "-c", code).stdout.strip()


@pytest.fixture(scope="module", autouse=True)
def _remove_pipx_apps() -> Iterator[None]:
    yield
    run(sys.executable, "-m", "pipx", "uninstall-all", expect=None)


@pytest.mark.incremental
class TestPipxLifecycle:
    def test_wheel_needs_a_target(self) -> None:
        result = gitnest("install", "-D", "--ext", ".whl", f"{HATCH}/{HATCHLING_OLD}", expect=1)
        assert "--venv is required when installing Python wheel files" in result.stderr
        assert "Downloaded file kept at" in result.stderr

    def test_pipx_install(self) -> None:
        info = gitnest_yaml("install", "-D", "--pipx", "--ext", ".whl", f"{HATCH}/{HATCHLING_OLD}")
        assert info["download"]["tag"] == HATCHLING_OLD
        assert (info["install"]["kind"], info["install"]["pipx_name"]) == ("pipx", "hatchling")
        assert pipx_apps() == ["hatchling 1.32.4"]
        assert (BIN_DIR / "hatchling").is_file()
        [record] = records(HATCH)
        assert (record["pipx_name"], record["pipx_suffix"]) == ("hatchling", None)

    def test_update_keeps_the_app_name(self) -> None:
        info = gitnest_yaml("install", "--update", "-D", f"{HATCH}/{HATCHLING_NEW}")
        assert info["download"]["filename"] == "hatchling-1.33.0-py3-none-any.whl"
        assert info["update"]["install"]["kind"] == "pipx"
        assert (info["update"]["switch"], [item["tag"] for item in info["update"]["removed"]]) == (None, [HATCHLING_OLD])
        assert pipx_apps() == ["hatchling 1.33.0"]
        assert [record["tag"] for record in records(HATCH)] == [HATCHLING_NEW]

    def test_uninstall_removes_the_pipx_app(self) -> None:
        [info] = gitnest_yaml("uninstall", HATCH)["removed"]
        assert (info["pipx_name"], info["pipx_exit_code"]) == ("hatchling", 0)
        assert pipx_apps() == []
        assert not (BIN_DIR / "hatchling").exists()
        assert records(HATCH) == []


@pytest.mark.incremental
class TestPipxSuffix:
    """A suffixed copy next to an app the user installed with pipx directly."""

    def test_an_app_pipx_already_has_is_not_adopted(self) -> None:
        run(sys.executable, "-m", "pipx", "install", "hatchling==1.32.4")
        result = gitnest("install", "-D", "--pipx", "--ext", ".whl", f"{HATCH}/{HATCHLING_OLD}", expect=1)
        assert "the app is already installed" in result.stderr
        assert records(HATCH) == []

    def test_install_with_suffix(self) -> None:
        info = gitnest_yaml("install", "-D", "--pipx", "--suffix", "x", "--ext", ".whl", f"{HATCH}/{HATCHLING_OLD}")
        assert (info["install"]["pipx_name"], info["install"]["pipx_suffix"]) == ("hatchlingx", "x")
        assert pipx_apps() == ["hatchling 1.32.4", "hatchlingx 1.32.4"]

    def test_update_keeps_the_suffix(self) -> None:
        gitnest("install", "--update", "-D", f"{HATCH}/{HATCHLING_NEW}")
        assert pipx_apps() == ["hatchling 1.32.4", "hatchlingx 1.33.0"]

    def test_uninstall_removes_only_the_suffixed_app(self) -> None:
        [info] = gitnest_yaml("uninstall", HATCH)["removed"]
        assert (info["pipx_name"], info["pipx_exit_code"]) == ("hatchlingx", 0)
        assert pipx_apps() == ["hatchling 1.32.4"]
        assert records(HATCH) == []


@pytest.fixture(scope="module")
def venv(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("venv") / "app"
    run("/usr/bin/python3", "-m", "venv", path)
    return path


@pytest.mark.incremental
class TestVenvWheel:
    result: ClassVar[Result | None] = None

    def test_venv_must_be_a_venv(self, tmp_path: Path) -> None:
        result = gitnest("install", "-D", "--venv", tmp_path, "--ext", ".whl", f"{HATCH}/{HATCHLING_OLD}", expect=1)
        assert "Virtual environment root must contain pyvenv.cfg" in result.stderr

    def test_install_into_venv(self, venv: Path) -> None:
        type(self).result = gitnest("--yaml", "install", "-D", "--venv", venv, "--ext", ".whl", f"{HATCH}/{HATCHLING_OLD}")
        assert installed_version(venv / "bin" / "python", "hatchling") == "1.32.4"
        [record] = records(HATCH)
        assert record["kind"] == "python_wheel"

    def test_pip_output_goes_to_stderr_and_yaml_stays_clean(self) -> None:
        assert self.result is not None
        info = yaml.safe_load(self.result.stdout)
        assert (info["install"]["kind"], info["install"]["exit_code"]) == ("python_wheel", 0)
        assert "Successfully installed hatchling-1.32.4" in self.result.stderr

    def test_update_is_rejected_before_downloading(self) -> None:
        result = gitnest("install", "--update", "-D", f"{HATCH}/{HATCHLING_NEW}", expect=1)
        assert "Wheels installed with --venv cannot be updated" in result.stderr
        assert "Retry with" not in result.stderr
        assert not tag_dir(HATCH, HATCHLING_NEW).exists()

    def test_uninstall_leaves_the_package_and_says_how_to_remove_it(self, venv: Path) -> None:
        [info] = gitnest_yaml("uninstall", HATCH)["removed"]
        assert info["notes"] == [
            (
                f"gitnest does not remove packages from virtual environments: hatchling is still installed in {venv}. "
                f"Remove it with {venv / 'bin' / 'python'} -m pip uninstall hatchling."
            )
        ]
        assert not tag_dir(HATCH, HATCHLING_OLD).exists()
        assert installed_version(venv / "bin" / "python", "hatchling") == "1.32.4"
        assert records(HATCH) == []
