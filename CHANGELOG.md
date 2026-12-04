# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-04

First release. Entries describe what gtr does in this version.

### Added

- Release lookup: `gtr tag` and `gtr release` (`list`, `latest`, `get`) with draft/prerelease/stable classification, and `gtr track` for commit summaries with CSV export.
- `gtr download TARGET` for release targets `PROVIDER/OWNER/REPO[/TAG][/SELECTOR]` or GitHub URLs, selecting the asset for this machine by OS, architecture, and Linux libc (with Rosetta, Windows ARM64, musl, and 32-bit fallbacks); narrow it with `--ext`, `--os`, `--arch`, `--asset-name`, extension selectors, or quoted name patterns, see every decision with `--dry-run`, and fall back to source archives.
- Per-OS asset preferences in the configuration: `assets.<os>.preferred_extensions` and `preferred_variants`.
- `gtr install` for archives (`.tar`, `.tgz`, `.tar.gz`, `.zip`, extracted safely with execute bits kept), AppImages, Windows executables and installers, Python wheels into a virtual environment (`--venv`), and Python apps through pipx (`--pipx [--suffix]`); `-D` downloads and installs in one step.
- Installs refuse files built for another OS, architecture, or libc unless `--ignore-platform` is passed.
- `.deb`/`.rpm` handoff: gtr prints the `sudo apt|dnf|zypper install` command and records the package with `gtr install --confirm`; it never runs `sudo`.
- Launchers in `~/.local/bin` (or `BIN_DIR`/`$XDG_BIN_HOME`) with `--link NAME:PATH`, user-menu shortcuts, launcher-name conflict checks, and `gtr ensurepath` to put the launcher directory on PATH.
- Install records in `~/.gtr/installs.yaml` with selection inputs and origin; `gtr list [--installed]`, `gtr uninstall` (keeps launchers it no longer owns and hands off system package removal), and `gtr install --update`, which reuses links, selection options, asset kind, and pipx suffix.
- Manually downloaded apps through the `direct` provider (`--untrusted --from direct/PUBLISHER/APP/VERSION` with `--origin`), and custom providers defined in the configuration.
- `gtr config` to edit the user configuration in the platform config directory, `--yaml` output for every command, and short error messages without tracebacks, including hints for GitHub 404, 401, and rate-limit errors.
- Python API: `Github`, `Remote`, `install()`, `install_from_url()`, `update()`, `uninstall()`, `list_apps()`, and their result dataclasses.
