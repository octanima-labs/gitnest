"""Integration suite: the installed ``gitnest`` CLI against live GitHub and GitLab releases.

Runs only inside the Docker image built by ``tests/integration/run.sh``; it writes to
the real HOME (``~/.gitnest``, ``~/.local/bin``, ``~/.config/gitnest``) and runs ``sudo apt``.

Test classes are ordered lifecycles marked ``incremental``: once a step fails, the
remaining steps of that class xfail instead of reporting follow-on failures.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

HOME = Path.home()
APP_DIR = HOME / ".gitnest"
BIN_DIR = HOME / ".local" / "bin"
CONF_FILE = HOME / ".config" / "gitnest" / "conf.yaml"
METADATA_FILE = APP_DIR / "installs.yaml"
GITNEST = shutil.which("gitnest") or "gitnest"
# Read once at import: the root conftest removes token variables from every test's
# environment, so gitnest normally authenticates through conf.yaml.
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")

# Pinned releases keep results repeatable; only explicit "latest" tests follow upstream.
FRIDA = "github/frida/frida"
FRIDA_OLD = "17.29.0"
FRIDA_TAG = "17.30.0"
FRIDA_TAG_SHA = "560bd829ce49a448924ecf31401723cf443de2d9"
FD = "github/sharkdp/fd"
FD_TAGS = ("v10.5.0", "v10.5.1", "v10.5.2")
FD_DEB_TAG = "v10.4.2"
NVIM = "github/neovim/neovim"
NVIM_OLD = "v0.12.6"
NVIM_NEW = "v0.12.7"
HATCH = "github/pypa/hatch"
HATCHLING_OLD = "hatchling-v1.32.4"
HATCHLING_NEW = "hatchling-v1.33.0"
ASCIINEMA = "github/asciinema/asciinema"
ASCIINEMA_OLD = "v3.2.0"
ASCIINEMA_NEW = "v3.2.1"
BAT = "github/sharkdp/bat"
BAT_DIGEST_TAG = "v0.26.1"  # assets uploaded after June 2025: GitHub publishes digests
BAT_DIGEST_SHA = "726f04c8f576a7fd18b7634f1bbf2f915c43494c1c0f013baa3287edb0d5a2a3"
BAT_MISMATCH_TAG = "v0.26.0"
BAT_OLD_TAG = "v0.25.0"  # no digests and no checksum files
GH = "github/cli/cli"
GH_TAG = "v2.40.0"  # goreleaser gh_2.40.0_checksums.txt, no digests
GH_SHA = "17f3c21f3f4c3b0175a9a0ee8f8e42e36f58e2713de81440ea9c0cb94c5a08a8"
GLAB = "gitlab/gitlab-org/cli"
GLAB_TAG = "v1.135.0"
GLAB_TAG_SHA = "97b6c4d8327a8c49a4059d71a4a8fff8c78bec5f"


@dataclass(frozen=True)
class Result:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def output(self) -> str:
        return self.stdout + self.stderr

    def yaml(self) -> Any:
        return yaml.safe_load(self.stdout)


def run(*args: str | Path, expect: int | None = 0, env: dict[str, str] | None = None) -> Result:
    """Run a command non-interactively (stdin is not a TTY) and check its exit code."""
    argv = tuple(str(arg) for arg in args)
    process = subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **(env or {})},
        timeout=900,
    )
    result = Result(argv, process.returncode, process.stdout, process.stderr)
    if expect is not None:
        assert result.returncode == expect, (
            f"{' '.join(argv)} exited {result.returncode}, expected {expect}\n"
            f"--- stdout\n{result.stdout}\n--- stderr\n{result.stderr}"
        )
    return result


def gitnest(*args: str | Path, expect: int | None = 0, env: dict[str, str] | None = None) -> Result:
    return run(GITNEST, *args, expect=expect, env=env)


def gitnest_yaml(*args: str | Path) -> Any:
    return gitnest("--yaml", *args).yaml()


def dry_run(*args: str | Path) -> dict[str, Any]:
    """Selection report of ``gitnest download --dry-run`` (no download)."""
    return gitnest_yaml("download", "--dry-run", *args)


def records(repo_key: str) -> list[dict[str, Any]]:
    """Install records of one repository, read straight from installs.yaml."""
    if not METADATA_FILE.exists():
        return []
    data = yaml.safe_load(METADATA_FILE.read_text()) or {}
    return list(((data.get("repos") or {}).get(repo_key) or {}).get("installs") or [])


def tag_dir(repo_key: str, tag: str) -> Path:
    return APP_DIR.joinpath(*repo_key.split("/"), tag)


def write_conf(extra: dict[str, Any] | None = None, *, token: bool = True) -> None:
    CONF_FILE.parent.mkdir(parents=True, exist_ok=True)
    base = {"github": {"token": GITHUB_TOKEN}} if token else {}
    CONF_FILE.write_text(yaml.safe_dump({**base, **(extra or {})}))


@contextmanager
def conf(extra: dict[str, Any]) -> Iterator[None]:
    """Temporarily add top-level keys to the user config file."""
    write_conf(extra)
    try:
        yield
    finally:
        write_conf()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "incremental: later steps xfail once a step fails")
    config.addinivalue_line("markers", "slow: large downloads; deselect with -m 'not slow'")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("GITNEST_INTEGRATION") == "1":
        return
    skip = pytest.mark.skip(reason="integration tests run in Docker: tests/integration/run.sh")
    for item in items:
        item.add_marker(skip)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Iterator[None]:
    outcome = yield
    report = outcome.get_result()  # type: ignore[attr-defined]
    if "incremental" in item.keywords and report.failed and item.parent is not None:
        item.parent._previousfailed = item  # type: ignore[attr-defined]


def pytest_runtest_setup(item: pytest.Item) -> None:
    if "incremental" in item.keywords and item.parent is not None:
        failed = getattr(item.parent, "_previousfailed", None)
        if failed is not None:
            pytest.xfail(f"previous step failed: {failed.name}")


@pytest.fixture(scope="session", autouse=True)
def github_token() -> None:
    if not GITHUB_TOKEN:
        pytest.exit("GITHUB_TOKEN is not set; run through tests/integration/run.sh", returncode=2)
    write_conf()
