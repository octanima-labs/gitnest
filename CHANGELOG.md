# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **BREAKING** Status messages (selected asset, download, install, update, uninstall, PATH and config results, handoff commands, errors) and interactive questions moved from stdout to stderr. stdout now carries only data: `track`, `tag`, `release`, `list`, `--dry-run` reports, and `--yaml` documents. Scripts that read human messages from stdout must read stderr or use `--yaml`.
- Messages are styled by level and reported when each step happens, so the download is reported before the launcher question. Errors start with `[!]` instead of `gtr: error:`.
- Downloads stream to a `.part` file that is renamed once complete; a failed or interrupted download leaves no file to be reused by mistake.
- **BREAKING** `gtr tag` and `gtr release` take a positional `TARGET` (`PROVIDER/OWNER/REPO[/TAG]` or a URL) instead of `--owner`, `--repo`, and `--url`: `gtr release get github/OWNER/REPO/TAG`.
- **BREAKING** `gtr track` takes `--repo PROVIDER/OWNER/REPO` for commit IDs instead of `--owner`/`--repo`; `--url` is gone (pass commit URLs as arguments).
- **BREAKING** URLs resolve to `github`, `gitlab`, or `gitea` only on `github.com`, `gitlab.com`, or `gitea.com`. Other hosts need a custom provider entry; the error shows the entry to add.
- **BREAKING** A custom provider's `provider` must be `github`, `gitlab`, or `gitea`.
- `AssetInfo.size` and `ReleaseInfo.id` may be `None`, and `AssetInfo` has a `label`; dry-run reports include each asset's `label`.
- `gtr uninstall NAME` matches any trailing part of `PROVIDER/OWNER/REPO` made of whole segments; owners can no longer contain `~`.
- Tokens are sent per request and only to their instance's web and API hosts, never to download hosts.
- Release assets and source archives download through the provider API; file names and recorded origins keep the browser URLs.
- HTTP error explanations name the provider instance and its token key.

### Added

- Progress bars for downloads and archive extraction, and spinners for GitHub queries, pipx, and app removal, shown when stderr is a terminal.
- `-q/--quiet` and `-v/--verbose` on every command.
- Interactive launcher naming: without `--link`, gtr asks each launcher name, proposing the repository name; taken or invalid names are asked again.
- Install and update output lists the created launchers with their targets, the shortcuts, and every result note.
- GitHub Enterprise: custom providers with `provider: github` support downloads, `install -D`, updates, `tag`, `release`, and `track`, with the API at `url/api/v3` or `api_url`.
- Per-instance tokens: `NAME.token` for a custom provider `NAME`.
- Private repositories download with a token that grants access.
- Custom provider URLs may include a path prefix.
- GitLab: `gitlab` (gitlab.com) and custom providers with `provider: gitlab` (API at `url/api/v4` or `api_url`) support downloads, `install -D`, updates, `tag`, `release`, and `track`, with GitLab URLs (nested groups before `/-/`), release links selected by the file they deliver (labels shown in `--dry-run` and `release --yaml`), source archives in `.zip`, `.tar.gz`, `.tar.bz2`, and `.tar`, and private projects through the API with `gitlab.token` or `NAME.token`.
- Release classification `upcoming` for GitLab releases dated in the future.
- Release channels: without a tag, `download`, `install -D`, updates, and `release latest` use the newest stable release; `--pre` includes pre-releases (GitHub's flag; GitLab tags with pre-release suffixes such as `-rc1`, `b2`, `.dev3`, and future releases, which GitLab lookups classify as `prerelease` and `upcoming`). `install -D` records the channel, and `install --update -D` keeps it.
- Nested projects in release targets: a `-` segment closes the project path (`gitlab/GROUP/SUBGROUP/REPO/-/TAG`, also in `--from`, lookups, and `track --repo`) for `gitlab`, custom GitLab providers, and `direct`. Nested owners are stored as `GROUP~SUBGROUP` directories and shown as `GROUP/SUBGROUP`.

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
