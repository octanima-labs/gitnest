# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.9.0] - 2026-12-27

### Breaking Changes

- `APP_DIR` must be on a file system with hard links: downloads are published with a hard link (see Changed), so file systems without them, such as FAT or exFAT and some network shares, now fail to download.

### Added

- SHA-256 verification of every file gitnest downloads, reuses, or installs, before anything is extracted, linked, run, or handed off. The expected digest is the first available of `--sha256`, the digest the forge publishes (GitHub, for assets uploaded since June 2025), a per-asset checksum file (`ASSET.sha256`, `ASSET.sha256sum`), and the release-wide checksum files (`SHA256SUMS`, `checksums.txt`, `*_checksums.txt`, in GNU or BSD format). A mismatch fails and installs nothing; disagreeing checksum files fail before the download. Checksum files are read into memory only, at most 8 files of 1 MiB per file verified; one that cannot be read fails rather than installing unverified. Without any digest the file is installed and reported as unverified.
- `--sha256 HEX` for `gitnest download` and `gitnest install` (one-step, local, `--update`, `--confirm`): 64 hexadecimal characters, optionally prefixed with `sha256:`; another value is a usage error (exit 2). For local files, including `direct` apps installed with `--untrusted --from`, it is the only digest, checked without network access; a mismatch keeps the file.
- `--require-digest` and the `REQUIRE_DIGEST` setting (default `false`): a file without an expected digest fails before it is downloaded or installed.
- Install records keep the file's digest and the verification outcome (`sha256`, `digest_source`, `checksum_file`; the metadata format is unchanged). `gitnest list` shows `digest=verified(SOURCE)`, `digest=unverified`, or `digest=unknown` for records of earlier versions. `.app` directories are recorded as unknown and refuse `--sha256`.
- YAML: a `verification` mapping (`status`, `source`, `checksum_file`, `sha256`) in Download, `download` of one-step installs, Install result, and List item; a `digest` mapping in the Dry-run report; `digest` in Asset. YAML schema unchanged.
- Handoff confirm commands of `.deb`/`.rpm` packages and Windows installers carry `--sha256` with the verified digest, so confirmed records are verified. A mismatch of `install -D` suggests the same `gitnest install -D` command; a retry after a failed install of a verified download adds `--sha256`.
- Dry runs report the digest source that would be used and whether required verification would block the file.
- The terminal UI's install panel has a SHA-256 field and a Require digest toggle, shows the digest source after a check (also for a picked tied asset), withholds downloads and installs that required verification blocks, and reports the verification of results. Version details show the verification and the recorded digest.
- Library: `gitnest.digests`, `gitnest.Verification`, `gitnest.DigestPlan`, `ReleaseRemote.expected_digest()` and `plan_digest()`, `sha256=`/`require_digest=` on the download, install, update, check, and confirm functions, `AssetInfo.digest`, and the errors `DigestMismatchError`, `DigestConflictError`, `DigestRequiredError`, and `ChecksumFileError` (all `ValueError`).

### Changed

- Reused downloads are hashed again before use. A reused file that fails is removed when no installed version uses its directory (so a rerun downloads it again) and kept otherwise; GitLab downloads, which have no size to check, now get a real reuse check when a digest exists.
- Downloads are written to a temporary file of their own (`FILENAME.RANDOM.part`) and published with a hard link that never replaces an existing file, so concurrent downloads of the same file no longer overwrite each other.

## [0.8.0] - 2026-12-23

### Added

- Bare executables: release assets that are a single native program file without an extension, such as `asciinema-x86_64-unknown-linux-gnu` and `asciinema-aarch64-apple-darwin` (Linux and macOS). A name counts when it has no extension (no dot, or a version-like last part such as `tool-1.2.3-linux-amd64`; `.so` or `.vsix` files never count) and names an OS. `gitnest install -D github/asciinema/asciinema --link asciinema` now works: the file stays in the tag directory, is made executable, and gets launchers, with updates beside the old version, `gitnest switch`, retention, and uninstall as for AppImages. Request the kind with `--ext executable`, `executable` in `assets.linux`/`assets.macos` `preferred_extensions`, or a pattern (which also reaches files whose names name no OS). Local installs accept such files too (`gitnest install --untrusted --from PROVIDER/OWNER/REPO/TAG ./tool`). Library: `gitnest.utils.install_executable()` and `gitnest.platforms.is_bare_name()`.
- Before installing a bare executable, gitnest checks that it is an ELF (Linux) or Mach-O (macOS, single or universal) program for an architecture this machine runs; a script, text file, or foreign program fails with nothing recorded, keeping a `-D` download with a retry command. `--ignore-platform` skips only the architecture part.
- Bare executables get launchers but no user-menu shortcuts; their launcher names are checked against the launcher directory only, and `--icon` is not used (with a note). A switch between a bare executable version and an archive or AppImage version removes or recreates the app's shortcuts to match the target.
- `executable` is a new value of `kind` in install results and list items, also for downloaded ELF or Mach-O files without an extension (listed as `file` before). YAML schema unchanged.
- `gitnest install --update -D` keeps selecting bare executables for apps installed from one.

### Changed

- Asset selection on Linux and macOS: when a release has a bare executable for this machine, a fresh `gitnest download` or `gitnest install -D` now picks it over an asset that names no OS (such as `completions.tar.gz`), over a 32-bit x86 build on x86_64, over an x86_64 build under Rosetta on Apple silicon, and over a musl build on a glibc host. A bare executable that ties with an archive or AppImage still loses, so releases without bare executables select the same asset as before, and installed apps keep their kind on update.
- `gitnest switch` from an AppImage or standalone executable version to an archive version points each launcher at the archive executable its name matches (as `--link NAME` does) instead of failing.

## [0.7.0] - 2026-12-09

### Breaking Changes

- gitnest never runs Windows installers (`.msi` files, and `.exe` files whose name contains `setup`, `installer`, or `install`). `gitnest install -D` downloads a selected installer and prints a PowerShell handoff, `Start-Process -Wait -FilePath 'PATH'; gitnest install --confirm 'PATH' --origin 'URL'` (`msiexec /i` for `.msi`), exits 0, and records nothing, as it does for `.deb`/`.rpm`. `gitnest install PATH` for a local installer exits 1 with the same command. Installers started with no arguments waited for clicks and hung in sessions without a desktop (SSH, CI, front ends); front ends now run them with their own arguments and then confirm. The library's `install(..., expected_paths=)` parameter is gone, and `InstallInfo` lost the informational `verified_paths` and `installed_programs` fields.
- Windows installers are selected only on request: `--ext .msi`/`.exe`, an extension or pattern selector such as `'github/OWNER/REPO/*Setup*.exe'`, an exact asset URL, or `assets.windows.preferred_extensions` (`--asset-name` alone does not request them). Otherwise `-D` and `gitnest download` choose among archives, standalone executables, and wheels, and `--dry-run` lists each excluded installer with how to request it. For example, `gitnest install -D github/laurent22/joplin` on Windows now selects `JoplinPortable.exe` instead of failing as ambiguous. Some portable apps keep their data next to the executable, inside the version directory; request the setup for the installed app.
- An install that records nothing and is not a handoff fails: a pip or pipx run that exits with an error (or cannot start) now exits 1 with no `--yaml` document, naming the command and its exit code and keeping the source, instead of exiting 0. After `-D`, the error also shows the kept download and a retry command that repeats `--pipx`, `--suffix`, and `--venv`; a failed pipx update says that the previous version was already removed. The library raises the new `gitnest.InstallFailedError`.

### Added

- `gitnest install --confirm PATH` for a Windows installer (Windows only) records a `windows_installer` install on the caller's acknowledgment, with `verified: false` and a note; `--program NAME` records it only when Windows lists an installed program whose name contains `NAME` (any case), with the matched names and versions. Confirming replaces earlier installer records of the repository. Library: `gitnest.confirm_windows_installer()` and `gitnest.InstalledProgram`.
- The `handoff` mapping gains `kind` (`system_package` or `windows_installer`) and `installer_command`; its `package_manager` is `null` for Windows installers. Install results and list items gain `verified` and `programs`; `gitnest list --installed` shows `verified`/`unverified`. YAML schema unchanged.
- The terminal UI's install panel shows the installer handoff with Copy and Confirm install, as for system packages.

### Changed

- Uninstalling a Windows installer record notes that the program must be removed from Windows Settings, naming it when `--program` recorded it.
- On Windows, commands in messages (failed pip/pipx runs, `Running:` lines, retry hints, the venv `pip uninstall` note) are PowerShell lines: arguments are single-quoted only when needed (`'` doubled) and a quoted program gets the `&` call operator, so they paste into PowerShell as shown.

## [0.6.0] - 2026-12-08

### Added

- Linux user-menu shortcuts show the app's icon. For AppImages, gitnest reads the AppImage's root desktop entry and icon (running its runtime with `--appimage-extract` in a temporary directory; the app does not start) and stores the icon with the installed version; the shortcut also gets the app's `StartupWMClass`, so the running window groups under it, and its `Categories`. Archives use an icon they ship for the linked executable (a matching desktop entry, else a single `share/icons/hicolor` icon). `--icon PATH` on `gitnest install` and `gitnest switch` (library `icon=`) sets the icon explicitly; updates keep an `--icon` image and otherwise use the new release's icon, and `gitnest switch` shows each version's own icon. When the icon cannot be read, a note says why and the install still succeeds. Install and switch results gain `icon_path` and `icon_source` (YAML schema unchanged). Windows and macOS shortcuts carry no icon; there `--icon` is ignored with a note.
- `--link NAME` without a path, on `gitnest install` (including `-D` and `--update`) and `gitnest switch`: the launcher runs the executable named `NAME` (ignoring case, `.AppImage`, and Windows suffixes such as `.exe`), else the only executable detected, so `-l rg` links `rg` on Linux and macOS and `rg.exe` on Windows. When neither picks exactly one, the install fails before creating launchers and lists the executables. Library callers pass `links=[("rg", None)]`; the new `gitnest.LinkSpec` alias types the pairs.
- Tokens from the environment, as with `gh` and `glab`: `GH_TOKEN`, then `GITHUB_TOKEN`, for github.com and `GITLAB_TOKEN` for gitlab.com. A non-empty variable takes precedence over `github.token`/`gitlab.token` in the configuration file, so hosts that export one for other tools now send it to github.com (unset it for a run with `env -u`). The variables reach only github.com/api.github.com and gitlab.com, never custom providers, gitea.com, or download hosts. A rejected token is reported with its source, rate-limit hints name the variable, and `-v` logs which source supplied each instance's token (never its value). `gitnest.remotes.token_for()` returns an instance's token and source.
- `gitnest config` also names the system configuration files that exist (such as `/etc/xdg/gitnest/conf.yaml`), whose values apply below the user file; `--yaml` adds them as `system_paths` (YAML schema unchanged).

### Changed

- Requires confease 8 (`confease>=8,<9`), which reads configuration files as UTF-8 on every platform. On Windows, a `conf.yaml` saved in a legacy code page with non-ASCII text now fails to load with a message asking to re-save it as UTF-8.

## [0.5.1] - 2026-12-07

### Changed

- The documentation moved to https://octanima-labs.github.io/gitnest, built from `docs/` with an API reference generated from the docstrings and deployed for each release; the README is now a short landing page with the gitnest logo.
- `gitnest --help` and `gitnest install --help` lead with installing apps from releases; the install description separates `-D` from local files.
- Package metadata lists Python 3.14, console and installation topics, and keywords, and links the documentation site; the source distribution no longer ships the logo images.

## [0.5.0] - 2026-12-06

### Breaking Changes

- The project is renamed from gtr to gitnest (the name `gtr` is taken on PyPI): the distribution is `gitnest` (`pipx install gitnest`), the Python package is `gitnest` (`import gitnest`), and the CLI is `gitnest`. Hints and handoff commands print `gitnest ...`; the logger is `gitnest`.
- The app directory defaults to `~/.gitnest` and the user configuration moved to the `gitnest` config directory (`~/.config/gitnest/conf.yaml` on Linux). Nothing is migrated: records and launchers hold absolute paths into the old directory, so either move `~/.config/gtr/conf.yaml` to the new location and set `APP_DIR: ~/.gtr` in it to keep managing existing installs, or uninstall them with gtr before switching. New Windows Start Menu shortcuts go to a `gitnest` folder, and the integration-test variables are `GITNEST_INTEGRATION*`.

### Added

- `gitnest` without a command on an interactive terminal opens an interactive interface: browse installed and downloaded apps by provider and owner, see each version's state (active, installed, downloaded only, missing), kind, channel, origin, and launchers, and switch (`s`/Enter), uninstall a version (`u`) or the app (`U`), delete a downloaded-only version (`x`), or clean the app's unused downloads (`c`) with the same rules and results as the CLI. Destructive actions ask for confirmation; system package versions show the removal command with copy and confirm actions. Without a terminal, or with `--yaml`, bare `gitnest` stays a usage error (exit 2).
- Textual is a direct dependency (`textual>=8,<9`); it was already installed through Confease.
- Install panel in the interactive interface (`i`): check a release target, URL, or local file (with its `--from` release and origin) without side effects, pick among tied assets, then Download, Install, Update, Install side by side, or Switch, with launcher names asked in a dialog, cancellable download progress, pip/pipx/installer output in the Messages pane, and the `.deb`/`.rpm` handoff with Copy and Confirm install.
- Library hooks for front ends: `choose_links=` on `install()`, `install_from_url()`, and `update()` (asked instead of the terminal); `install_from_url(expect_asset=)` installs exactly a checked asset or refuses before downloading; `resolution_names()`, `check_install_source()`, `check_install_options()`, and `gitnest.remotes.parse_from_target()`; `gitnest.ui.use_reporter()` routes progress, spinners, and child process output to a front end, and a cancellable download raises `gitnest.ui.Cancelled`.

## [0.4.0] - 2026-12-06

### Breaking Changes

- YAML schema 2 (`gtr --yaml --version` reports `yaml_schema: 2`). The Update result replaces `old_tag`, `old_install_id`, and `uninstall` with `switch` (a Switch result, or `null`) and `removed` (a list of Removed version mappings). The Uninstall result reports `removed` (one Removed version per version, each with its own `handoff` for system packages) and `promoted` instead of the single record's fields. In the Python API, `UninstallInfo` and `UpdateInfo` have the same new shape, and the per-version fields moved to `RemovedVersionInfo`.
- `gtr install --update` of archives, AppImages, and standalone `.exe` files keeps the old version installed: the new version is installed beside it and becomes active, and `KEEP_VERSIONS` (default `3`) removes the oldest inactive versions. Set `KEEP_VERSIONS: 1` for the previous footprint.
- `gtr uninstall NAME` without `--tag` or `--id` removes every installed version of the app instead of prompting or failing on ambiguity; removing more than one version asks on a terminal and needs `-y/--yes` otherwise. `uninstall()` takes `yes=True` for that and no longer prompts.
- Installing another version of an app that has an active version installs it inactive, without launchers or launcher questions, instead of asking for new launcher names.
- `--tag`/`--id` with `--update` select the version whose settings carry over; without them gtr uses the active version instead of prompting or failing when several versions are installed.

### Added

- `gtr switch NAME TAG [--id ID] [-l NAME:PATH ...]` (`gtr.switch()`) makes another installed version active by moving the launchers and shortcuts to it, for instant rollback. AppImages and standalone executables switch even when their file names carry the version.
- `KEEP_VERSIONS` setting: how many versions of an app stay installed (`null` keeps all); the active version is never removed.
- Uninstalling the active version with `--tag`/`--id` promotes the most recently installed remaining version, while no other version is active, and reports it.
- `gtr list` marks the active version (`active` in `--yaml` list items) and warns about an interrupted switch with the `gtr switch` command that completes it.
- A failed switch during an update removes the new version again, leaving the old one active.
- `gtr.installed_versions()` and `gtr.ask_launchers()` for callers that confirm removals or pick launchers themselves.
- `gtr clean [NAME] [--tag TAG] [--dry-run] [-y]` (`gtr.clean_downloads()`, `gtr.plan_clean()`) deletes downloads that no installed version uses and partial downloads, after listing them and asking on a terminal; `--yaml` reports `dry_run`, `paths`, and `freed` (YAML schema 2, new document).

## [0.3.0] - 2026-12-06

### Breaking Changes

- `gtr uninstall --yaml` for a system package record reports a `handoff` mapping (`package_manager`, `package_name`, `command`, `confirm_command`) instead of the flat `handoff_command` string; read `handoff.command` where you read `handoff_command`. In the Python API, `UninstallInfo.handoff_command` is replaced by `UninstallInfo.handoff` (a `HandoffInfo`).

### Added

- `gtr --version` prints the gtr version; `gtr --yaml --version` prints a mapping with `version` and `yaml_schema`, the number of the YAML schema (`gtr.YAML_SCHEMA`, now `1`).
- A documented YAML contract: the README's "YAML output" reference lists the fields of every `--yaml` document, which stay stable within a schema number, and the exit statuses programs can rely on (`0` success including handoffs, `1` failure with empty stdout, `2` usage error, `130` interrupted).
- `HandoffInfo.package_name`, set in uninstall handoffs, so a program can remove the package with its own tooling and then run `handoff.confirm_command`; install handoffs report it as `null`.

## [0.2.0] - 2026-12-04

### Breaking Changes

- Status messages (selected asset, download, install, update, uninstall, PATH and config results, handoff commands, errors) and interactive questions moved from stdout to stderr. stdout now carries only data: `track`, `tag`, `release`, `list`, `--dry-run` reports, and `--yaml` documents. Scripts that read human messages from stdout must read stderr or use `--yaml`.
- `gtr tag` and `gtr release` take a positional `TARGET` (`PROVIDER/OWNER/REPO[/TAG]` or a URL) instead of `--owner`, `--repo`, and `--url`: `gtr release get github/OWNER/REPO/TAG`.
- `gtr track` takes `--repo PROVIDER/OWNER/REPO` for commit IDs instead of `--owner`/`--repo`; `--url` is gone (pass commit URLs as arguments).
- URLs resolve to `github`, `gitlab`, or `gitea` only on `github.com`, `gitlab.com`, or `gitea.com`. Other hosts need a custom provider entry; the error shows the entry to add.
- A custom provider's `provider` must be `github`, `gitlab`, or `gitea`.
- `AssetInfo.size` and `ReleaseInfo.id` may be `None`, and `AssetInfo` has a `label`; dry-run reports include each asset's `label`.
- `gtr uninstall NAME` matches any trailing part of `PROVIDER/OWNER/REPO` made of whole segments; owners can no longer contain `~`.

### Added

- Progress bars for downloads and archive extraction, and spinners for provider API queries, pipx, and app removal, shown when stderr is a terminal.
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

### Changed

- Messages are styled by level and reported when each step happens, so the download is reported before the launcher question. Errors start with `[!]` instead of `gtr: error:`.
- Downloads stream to a `.part` file that is renamed once complete; a failed or interrupted download leaves no file to be reused by mistake.
- Tokens are sent per request and only to their instance's web and API hosts, never to download hosts.
- Release assets and source archives download through the provider API; file names and recorded origins keep the browser URLs.
- HTTP error explanations name the provider instance and its token key.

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
