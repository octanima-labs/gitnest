# GTR - Git Toolkit for Remotes

A CLI and Python library to track commits, inspect releases, and download and manage app assets
from github.com, gitlab.com, GitHub Enterprise, and self-managed GitLab instances.
Gitea operations are not implemented yet.

Functionalities:

- [x] Check releases (tags)
- [x] Check assets inside a tag
- [x] Download asset (latest or specific version)
- [x] "Install" asset. Download and performs some actions to make the tool executable.
- [x] track commits


Remotes:

- [x] Github
- [x] GitHub Enterprise (custom providers)
- [x] Gitlab (gitlab.com and self-managed instances)
- [ ] Gitea

## Installation

## Usage

### Library usage

```python
from gtr import Github, Platform, Remote, ensure_path, install, install_from_url, list_apps, update
from gtr.remotes import remote_for


my_repo = Github(owner='owner', repo='repo')  # github.com
corp_repo = remote_for('corp', 'owner', 'repo')  # a configured GitHub Enterprise provider

remote = Remote.parse_url(url) # Deduce provider instance, owner, and repo.

my_repo.list_releases()
my_repo.list_tags()
download = my_repo.download_asset()  # latest release, asset for this machine
download = my_repo.download_asset(tag='v1.0.0', ext='.tar.gz', filters=['musl'])
download = my_repo.download_asset(platform=Platform('macos', 'arm64'))
install(download)
update(download)
install_from_url('github/owner/repo')  # download + install in one step (URLs work too)
Remote.parse_target('github/owner/repo/v1.0.0/.tar.gz')  # release target -> provider, repo, tag, selector
list_apps()
ensure_path()
```

Library calls print nothing and show no progress. gtr reports its steps through
the standard `logging` module under the `gtr` logger (a `NullHandler` keeps it
silent by default); configure logging to see them.

### CLI usage

Start with help, then explore a command:

```sh
gtr --help
gtr download --help
gtr install --help
gtr tag get --help
```

For example, install an app, inspect a repository's latest release, or list installed apps:

```sh
gtr install -D github/astral-sh/uv
gtr release latest github/astral-sh/uv
gtr list --installed
```

The release lookup uses the provider's API and requires network access.
In the reference below, uppercase values such as `OWNER`, `TAG`, and `PATH`
are placeholders for your repository, version, or local path. `TARGET` is a
[release target](#release-targets) such as `github/OWNER/REPO/v1.0.0` or a URL.

```text
gtr track COMMIT_URL [COMMIT_URL ...]
gtr track --repo PROVIDER/OWNER/REPO SHA [SHA ...]
gtr track --output commits.csv COMMIT_URL [COMMIT_URL ...]

gtr tag list PROVIDER/OWNER/REPO|URL
gtr tag latest PROVIDER/OWNER/REPO|URL
gtr tag get PROVIDER/OWNER/REPO/TAG|URL

gtr release list PROVIDER/OWNER/REPO|URL
gtr release latest PROVIDER/OWNER/REPO|URL
gtr release get PROVIDER/OWNER/REPO/TAG|URL

gtr download [SELECTION] TARGET
gtr install -D|--download [SELECTION] [-k|--keep-source] [-l|--link NAME:PATH ... | --no-links] TARGET
gtr install --update -D|--download [SELECTION] [--tag OLD_TAG] [--id ID] TARGET
gtr install [-k|--keep-source] [-l|--link NAME:PATH ... | --no-links] PATH
gtr install -u|--untrusted --from PROVIDER/OWNER/REPO/TAG [--origin TEXT] \
  [-l|--link NAME:PATH ... | --no-links] PATH
gtr install --venv PATH PATH_TO_WHEEL.whl
gtr install --pipx [--suffix SUFFIX] PATH
gtr install --update [-k|--keep-source] [--tag OLD_TAG] [--id ID] PATH
gtr install --update --untrusted --from PROVIDER/OWNER/REPO/NEW_TAG \
  [--origin TEXT] [--tag OLD_TAG] [--id ID] PATH
gtr install --confirm [-k|--keep-source] [--untrusted --from PROVIDER/OWNER/REPO/TAG] PACKAGE.deb|PACKAGE.rpm
gtr uninstall [-k|--keep-source] [--tag TAG] [--id ID] [--confirm] NAME
gtr list [-i|--installed]

gtr ensurepath
gtr config

SELECTION: [--ext EXT] [--os OS] [--arch ARCH] [--asset-name SUBSTR ...] [--dry-run]
```

Use `--yaml` for structured output. For nested `tag` and `release` commands,
place it before the action, not after it:

```sh
gtr tag --yaml latest github/astral-sh/uv
gtr release --yaml get github/astral-sh/uv/0.5.0
gtr list --installed --yaml
```

`tag` and `release` take one `TARGET`, a [release target](#release-targets) or a
URL, never a selector. `get` needs a tag (`github/OWNER/REPO/TAG`, or a URL such as
`/releases/tag/TAG` or `/tree/TAG`) and matches it exactly (`v1.2.0` is not
`1.2.0`); `list` and `latest` take the repository only. `track` takes commit
URLs, or commit IDs with `--repo PROVIDER/OWNER/REPO`.

> **Breaking change:** `tag`, `release`, and `track` no longer accept `--owner`,
> `--url`, or (for `tag`/`release`) `--repo`. Write `gtr release get github/OWNER/REPO/TAG`
> instead of `--owner OWNER --repo REPO TAG`, and `gtr track --repo github/OWNER/REPO SHA`.

`--yaml` also works before the top-level command (`gtr --yaml list`).
`track --output PATH` writes CSV **and** prints results; an existing CSV is overwritten.

### Output, progress, and verbosity

stdout carries data only: `track`, `tag`, `release`, and `list` results, the
`--dry-run` report, and every `--yaml` document. Everything else goes to stderr:
status messages (selected asset, download, install result, created launchers
and shortcuts, notes), warnings such as the `.deb`/`.rpm` handoff command,
errors, and interactive questions. Messages appear when each step happens, with
a level prefix: `[*]` information, `[+]` success, `[-]` warning, `[!]` error.
So `gtr install --yaml -D ... > result.yaml` stays a valid YAML document even
when gtr asks which executables get launchers.

When stderr is a terminal, gtr shows a progress bar with size, speed, and
remaining time while downloading and extracting, and a spinner while it queries
a provider API, runs pipx, or removes an app directory. Redirected stderr gets the
messages without progress indicators, one line per message.

`-q/--quiet` shows only warnings, errors, and questions, without progress
indicators; `-v/--verbose` adds debug detail such as requested URLs and written
or removed files. Both work before or after the command name
(`gtr -q install ...` or `gtr install -q ...`) and cannot be combined.

### Errors and exit codes

`gtr track URL` requires a commit URL such as
`https://github.com/OWNER/REPO/commit/SHA`, not the repository homepage.
Alternatively, pass a commit ID with `gtr track --repo github/OWNER/REPO SHA`.

When a provider rejects a request, the error names the provider instance and the
likely cause: a missing owner, repository, or tag (tags match exactly; private
repositories also need a token), a rejected token, or an exhausted rate limit,
with the token key to set (`github.token`, or `NAME.token` for a custom provider).

Command failures print `[!] ...` to stderr without a Python traceback (shown
with `--verbose`), followed by hints such as the kept download and the retry
command, including when `--yaml` is used. Exit codes are `0` for success/help,
`1` for command failures, `2` for argument-parser errors, and `130` for Ctrl-C.
An interrupted or failed download leaves no partial file behind, so the next
run downloads it again. Library calls still raise their original exceptions.

### Downloads and installation

Downloads are saved under `APP_DIR/{provider}/{owner}/{repo}/{tag}/{filename}`, for example `~/.gtr/github/astral-sh/uv/0.5.0/uv-x86_64-unknown-linux-gnu.tar.gz`. `APP_DIR` defaults to `~/.gtr` on every OS and is managed by gtr; set `APP_DIR` in the configuration to move it. `{provider}` is `github`, `direct` (see [Apps without a forge](#apps-without-a-forge)), or the name of a configured custom provider, so the same `owner/repo` on two providers never shares a directory. If a tag contains `/`, only the directory name replaces `/` with `-`; API lookups still use the exact tag.

> **Upgrading from earlier versions:** gtr no longer reads the `APP_DIR/{owner}/{repo}/{tag}` layout, the `~/Apps` default, install records in `APP_DIR/.gtr`, or launchers in `APP_DIR/bin`, and does not migrate them. Before upgrading, uninstall your apps with the previous gtr version (`gtr list --installed` shows them), then upgrade, run `gtr ensurepath`, and reinstall them, for example with `gtr install -D github/OWNER/REPO`. Leftover `APP_DIR/.gtr` files and `APP_DIR/bin` directories are left untouched and can be deleted by hand.

#### Release targets

`gtr download` and `gtr install -D` take one argument, `TARGET`: a release target or a URL.

```text
PROVIDER/OWNER/REPO[/TAG][/SELECTOR]
```

```sh
gtr download github/OWNER/REPO                          # latest release, asset for this machine
gtr download github/OWNER/REPO/v1.2.0                   # release v1.2.0
gtr download github/OWNER/REPO/.AppImage                # latest release, AppImage kind (like --ext)
gtr download github/OWNER/REPO/v1.2.0/.zip              # release v1.2.0, .zip kind
gtr download 'github/OWNER/REPO/v1.2.0/*musl*.tar.gz'   # asset-name pattern (quote it)
gtr download github/OWNER/REPO/cli/v1.2.0/.zip          # tags may contain '/': tag cli/v1.2.0
```

- `PROVIDER` is required: `github`, or the name of a custom provider in the configuration (custom providers with `provider: github` are GitHub Enterprise instances and work like `github`; `gitlab` is gitlab.com, and custom providers with `provider: gitlab` are self-managed GitLab instances). `gitea` targets parse but their downloads are not implemented yet. `direct` targets fail with the `gtr install --untrusted --from direct/...` command to use instead.
- Without `TAG`, the target means the latest release.
- Projects in nested groups (GitLab subgroups, or `direct` apps grouped by publisher and product line) end their path with a `-` segment, as GitLab URLs do with `/-/`: `gitlab/GROUP/SUBGROUP/REPO/-/TAG/SELECTOR`. The last segment before `-` is the repository and the others form the owner (`GROUP/SUBGROUP`); `TAG` and `SELECTOR` follow `-` with the usual rules, and `gitlab/GROUP/SUBGROUP/REPO/-` alone means the latest release. Without `-`, the third segment is always the repository, so `gitlab/a/b/c/v1` means repository `b` with tag `c/v1`. Nested owners are accepted for `gitlab`, custom GitLab providers, and `direct`; `github` and `gitea` reject them. `-` works everywhere targets do, including `--from`, `tag`, `release`, and `track --repo`, and `github/OWNER/REPO/-/TAG` equals `github/OWNER/REPO/TAG`.
- `SELECTOR` is the last segment when it starts with `.` (an extension, same as `--ext`) or contains `*`, `?`, or `[` (an asset-name pattern). Everything between the repository and the selector is the tag. Git tag names cannot start a path component with `.` or contain those characters, so this is never ambiguous.
- Patterns match whole asset names, ignoring case. A pattern ending in a known extension (`*musl*.tar.gz`, `*.deb`) also sets the asset kind. Patterns narrow the assets before platform selection, which still applies: use `--os`/`--arch` to pick another platform. Unlike `--ext`, a pattern never falls back to the source archive. `*` alone selects nothing.
- Quote patterns, otherwise your shell may expand them (zsh fails with "no matches found").
- A selector and `--ext` cannot be combined; `--asset-name`, `--os`, and `--arch` can.

URLs are accepted by `download`, `install -D`, `tag`, `release`, and `track` (commit URLs). A URL resolves to `github` or `gitlab` only on `github.com` or `gitlab.com` (with or without `www.`); a URL on any other host resolves to the custom provider whose `url` matches it (see [Custom providers](#custom-providers)), and otherwise fails with the configuration entry to add. GitHub and GitHub Enterprise URLs accept the canonical forms `/commit/SHA`, `/releases/tag/TAG`, `/releases/latest`, `/releases/download/TAG/FILE`, `/archive/refs/tags/TAG.ext`, and `/tree/TAG`. A release asset URL (`/releases/download/TAG/FILE`) downloads exactly that file; an archive URL downloads the source archive. Neither accepts selection options. GitLab URL forms are listed in [GitLab](#gitlab).

#### GitLab

`gitlab/GROUP/PROJECT[/TAG][/SELECTOR]` targets gitlab.com; projects in subgroups use the nested form (`gitlab/GROUP/SUBGROUP/PROJECT/-/TAG`). GitLab URLs may name nested groups before `/-/`, and gtr accepts these routes after it:

- `releases` and `releases/permalink/latest`: the latest release.
- `releases/TAG`, `tags/TAG`, and `tree/TAG`: release `TAG`.
- `releases/TAG/downloads/FILEPATH` and `releases/permalink/latest/downloads/FILEPATH`: exactly that asset.
- `archive/TAG/FILE`: the source archive.
- `commit/SHA`: for `gtr track` only.

```sh
gtr install -D gitlab/gitlab-org/cli                                   # glab, latest release
gtr download --dry-run https://gitlab.com/gitlab-org/cli/-/releases/v1.135.0
gtr download 'gitlab/gitlab-org/gitlab-runner/v19.5.5/*x86_64.rpm'
gtr release --yaml get gitlab/gitlab-org/cli/v1.135.0
```

- GitLab release assets are release links. gtr names each one after the file it delivers: the last part of its direct asset path, else the file name in its URL, else its label. Patterns, `--asset-name`, and platform selection use that name; the link label (for example `package: RPM x86_64`) is shown by `--dry-run` and in `release --yaml` output.
- Links with a direct asset path, and source archives, download through the GitLab API, so private projects work with a token. Other links download from their own URL; links on other hosts (S3, project websites) never receive the token.
- Source archives come in `.zip`, `.tar.gz`, `.tar.bz2`, and `.tar`, are saved under GitLab's name (`PROJECT-TAG.EXT`), and are the fallback for those kinds when a release has no matching asset.
- "Latest" is the newest stable release (see [Release channels](#release-channels)). GitLab has no pre-release flag, so gtr treats tags with a pre-release suffix as pre-releases (listed as `prerelease`) and releases dated in the future as upcoming (listed as `upcoming`); with `--pre`, gtr uses the release GitLab reports as latest.
- GitLab reports no asset sizes: progress uses the server's length, and an existing download is reused without a size check.
- Self-managed GitLab older than 15.4 lacks the latest-release API; use a target with a tag there. Private assets served only through `/-/package_files/ID/download` links need a browser session and cannot be downloaded with a token.

#### Choosing the asset for your machine

For repository, release, and tag targets, `gtr download` and `gtr install -D` pick the release asset that fits this machine:

1. Checksum, signature, certificate, SBOM, and attestation files are ignored, and a target's pattern selector keeps only matching names.
2. Only kinds gtr can install on the target OS are considered (Linux: AppImage, `.tar`, `.tar.gz`, `.tgz`, `.zip`, `.whl`; Windows: `.zip`, `.exe`, `.msi`, `.whl`; macOS: `.tar`, `.tar.gz`, `.tgz`, `.zip`, `.whl`). `--ext EXT`, an extension selector, or a pattern ending in an extension restricts this to one kind.
3. `--asset-name SUBSTR` keeps assets whose name contains `SUBSTR`; `--asset-name ^SUBSTR` excludes them. The option is repeatable and case-insensitive.
4. Assets are matched on whole name tokens for the OS (`linux`, `windows`/`win`/`msvc`, `macos`/`darwin`/`apple`), the architecture (`x86_64`/`amd64`/`x64`, `arm64`/`aarch64`, `x86`/`i686`, `armv7`/`armhf`), and, on Linux, the libc (`gnu`, `musl`). Wheels are matched by their Python compatibility tags.
5. Fallbacks: Linux glibc accepts musl builds; macOS arm64 accepts universal, then x86_64 (Rosetta) builds; Windows arm64 accepts x64 builds; 64-bit x86 hosts accept 32-bit x86 builds only when no 64-bit build fits. Assets that name no OS are used only when no OS-specific asset fits.

The platform is detected from the machine, including Apple silicon under Rosetta and Windows ARM64 running x64 Python. Override it with `--os linux|windows|macos` and `--arch x86_64|arm64|x86|armv7` (aliases such as `darwin`, `amd64`, and `aarch64` are accepted).

Overrides are for downloading. `gtr install` refuses a file whose name marks another OS, architecture, or libc than this machine, using the same rules and fallbacks as selection (so a musl build on glibc or a 32-bit x86 build on x86_64 is accepted, and names without platform tokens, such as source archives and pure-Python wheels, fit anywhere). With `-D` the check runs before downloading, and for updates before the old install is removed. Pass `--ignore-platform` to install such a file anyway, for example under Wine or emulation.

Configured preferences (see [Asset preferences](#asset-preferences)) then decide among valid choices: `preferred_extensions` for the target OS are tried in order as if each were `--ext`, so the architecture and libc ranking happens within the preferred kind, and `preferred_variants` break any remaining tie. `--ext` or a selector that sets the kind replaces the extension preferences; patterns and `--asset-name` filters still apply first.

If several assets still fit, gtr asks you to choose on an interactive terminal and otherwise fails with the candidate list. If none fit, it lists every asset with the reason it was excluded, including formats gtr cannot install yet such as `.tar.xz`, `.tar.zst`, `.deb`, or `.dmg`. When `--ext` or an extension selector is an archive format and the release has no asset of that kind, gtr downloads the repository source archive instead (patterns never do). `--dry-run` prints the detected platform, every asset with its status, and the result without downloading; add `--yaml` for the same report as data.

#### Release channels

Without a tag, `gtr download`, `gtr install -D`, `gtr install --update -D`, and `gtr release latest` use the newest **stable** release. `--pre` includes pre-releases:

```sh
gtr install -D --pre github/OWNER/REPO          # follow release candidates
gtr release latest --pre gitlab/GROUP/APP
gtr download github/OWNER/REPO/v2.0.0-rc1       # a tag always wins, pre-release or not
```

- On GitHub and GitHub Enterprise, pre-releases and drafts are what GitHub flags as such; `--pre` takes the newest non-draft release.
- On GitLab, which has no pre-release flag, a tag counts as a pre-release when a version number is followed by `alpha`, `beta`, `rc`, `pre`, `preview`, `dev`, `nightly`, `snapshot`, or `canary` (`v2.0.0-rc1`, `v1.0.0-beta.2`, `1.2.0.dev3`), or by PEP 440 short forms (`1.2.0rc1`, `1.2.0b2`, `1.0a1`); releases dated in the future count too. `--pre` takes the release GitLab reports as latest.
- `install -D` records the channel (`stable` or `prerelease`) with its selection inputs (see `gtr list --installed --yaml`). `install --update -D` keeps it, so an app installed with `--pre` keeps following pre-releases; `--pre` on an update switches a stable record to `prerelease`. To return to stable, uninstall the app and install it again without `--pre`.
- `gtr tag latest` is unaffected: tags have no channel.
- `--dry-run` shows the channel and the release it chose.

#### One-step install

`gtr install -D TARGET` downloads into `APP_DIR/{provider}/{owner}/{repo}/{tag}/{filename}` and then installs that trusted file, with the same behavior and options as `gtr install PATH`:

```sh
gtr install -D github/OWNER/REPO                                   # latest release
gtr install -D github/OWNER/REPO/v1.2.0                            # specific version
gtr install -D --asset-name musl github/OWNER/REPO
gtr install -D 'github/OWNER/REPO/*musl*.tar.gz'
gtr install -D --pipx github/OWNER/REPO/.whl
gtr install -D --dry-run github/OWNER/REPO
gtr install -D https://github.com/OWNER/REPO/releases/tag/v1.2.0   # URLs work too
gtr install --update -D github/OWNER/REPO                          # upgrade to latest
```

`-D` cannot be combined with `--untrusted` or `--from`, and `--tag` is accepted only with `--update` (to pick the installed record to replace): the version comes from the target. Selection options and `--dry-run` require `-D`. Passing a URL, or a release target that is not an existing local path, without `-D` fails with a hint. Commit URLs are rejected. "Latest" means the newest stable release, or with `--pre` the newest release including pre-releases (see [Release channels](#release-channels)); repositories without releases fail with a message suggesting a target with a tag, and repositories with only pre-releases suggest `--pre`.

An already downloaded file is reused when its size matches the release asset; a size mismatch fails and names the file. If the install fails after the download, the file is kept and the error shows the `gtr install PATH` command to retry.

`--update -D` resolves the target release first and fails without downloading when that tag is already installed. It reuses the OS, architecture, libc, extension, `--asset-name` filters, and pattern recorded by the previous `-D` install unless you pass new selection options or a selector, which replace the recorded set. It also keeps the kind of the installed file (for example an AppImage stays an AppImage), even if your preferences changed since; pass `--ext`, an extension selector, or a pattern ending in an extension to switch kinds. A pattern that contains the version (`*1.2.0*`) will not match the next release, so prefer version-free patterns. If the new release no longer has that kind, the update fails before downloading. Install records created by `-D` store these selection inputs and the source URL or target; they appear in `gtr list --installed --yaml`.

#### System packages (.deb and .rpm)

gtr never installs or removes system packages and never runs `sudo`. Instead it downloads the package and prints one copy-paste command that pairs the package manager with a gtr confirmation, so gtr keeps tracking the app:

```sh
$ gtr install -D github/OWNER/REPO/.deb
Downloaded app_1.2.0_amd64.deb to /home/me/.gtr/github/OWNER/REPO/v1.2.0/app_1.2.0_amd64.deb
gtr does not install system packages. Run:
  sudo apt install /home/me/.gtr/github/OWNER/REPO/v1.2.0/app_1.2.0_amd64.deb && gtr install --confirm /home/me/.gtr/github/OWNER/REPO/v1.2.0/app_1.2.0_amd64.deb
```

- `.deb`/`.rpm` assets are chosen only when you ask for them, through `--ext`, a selector such as `github/OWNER/REPO/.deb` or `'github/OWNER/REPO/*.deb'`, or `assets.linux.preferred_extensions`. Preferences and `install -D` use them only when this machine's distribution supports them: Debian/Ubuntu family with `apt` for `.deb`, Fedora/RHEL family with `dnf` or SUSE family with `zypper` for `.rpm` (read from `ID`/`ID_LIKE` in `/etc/os-release`, with the package tools on `PATH`). `gtr download github/OWNER/REPO/.deb` works anywhere, for example to fetch a package for another machine.
- `install -D` exits `0` after printing the command and writes no install record; its confirm part passes `--origin` with the download URL, so the confirmed record keeps it. A local `gtr install ./app.deb` exits `1` with the same command; outside the downloaded layout the confirm part includes `--untrusted --from PROVIDER/OWNER/REPO/TAG` placeholders.
- `gtr install --confirm PATH` reads the package name and version from the file (`dpkg-deb` or `rpm`), checks the system package database (`dpkg-query` or `rpm`), and only then records a `system_package` install. It fails if the package is missing or installed at another version. Confirming a newer version replaces the older record of the same package, and the package file is removed unless `--keep-source` is given.
- `gtr uninstall NAME` for a system package prints `sudo apt remove PKG && gtr uninstall --confirm PROVIDER/OWNER/REPO --id ID`, exits `0`, and keeps the record; `gtr uninstall --confirm` checks the package is gone and then removes the record.
- `gtr install --update -D TARGET` keeps the package kind, downloads the new package, and prints the install-and-confirm command; the old record stays until you confirm.
- With `--yaml`, `install -D` output has `download` and `handoff` (`package_manager`, `command`, `confirm_command`), and `gtr list --installed --yaml` shows `package_name`, `package_version`, and `package_manager`.

> **Breaking changes:** `gtr download --ext` is now optional and narrows platform selection, so releases with several assets of the same kind no longer fail when one fits this machine. Release asset URLs now download that exact file instead of any asset with the same extension.

By default, `gtr install` only accepts paths inside that downloaded layout, `APP_DIR/{provider}/{owner}/{repo}/{tag}/{filename}`. Archives are extracted into the same `APP_DIR/{provider}/{owner}/{repo}/{tag}` directory as the downloaded asset, and AppImage files are marked executable in place.

Python wheel assets (`.whl`) can be downloaded like other release assets and installed only into an explicit virtual environment root with `gtr install --venv PATH WHEEL.whl`. The virtual environment must contain `pyvenv.cfg`; GTR runs that environment's Python with `-m pip install` (pip's output goes to stderr, so `--yaml` output stays parseable), records the venv, and deletes the wheel after a successful install unless `--keep-source` is used. Uninstall never removes packages from the venv, since it may have had them before; its note names the package and the exact `pip uninstall` command. Venv wheel installs cannot be updated: `--update` rejects them before downloading.

Use `gtr install --pipx PATH` for Python application archives or wheels that expose command-line entry points. GTR invokes `pipx` through the current Python environment, deletes the source after a successful install unless `--keep-source` is used, and passes `--suffix SUFFIX` to pipx when provided, so a second copy installs as `PACKAGESUFFIX` next to an existing one; updates keep the recorded suffix. With `--keep-source`, archive sources are also extracted into the repo/tag directory and pipx installs from that extracted directory.

Successful installs are recorded as YAML metadata in `APP_DIR/installs.yaml`, grouped by `provider/owner/repo` with multiple install records per repo. Records include the provider, the installed tag, absolute source and destination paths (relative `PATH` arguments are resolved, so uninstall works from any directory), extracted executables, created links and shortcuts, process details, notes, the pipx package name when applicable, and the [origin](#install-origin) when known. Failed process installs are not recorded. For pipx installs, GTR records the app name pipx reports (package name plus suffix, as `pipx uninstall` needs it) and the suffix; it raises if the app name cannot be determined, or if pipx reports the app as already installed (pipx then changes nothing). Uninstall runs `pipx uninstall` first and stops with nothing removed if it fails, unless pipx no longer has the app.

Use `gtr uninstall NAME` to remove an installed record from metadata and clean up recorded artifacts. `NAME` can be `provider/owner/repo`, or any trailing part of it made of whole segments (`owner/repo`, `subgroup/repo` for nested owners, or the repo name) when it identifies a single installed repository; otherwise gtr lists the matching `provider/owner/repo` names. If multiple records match, use `--tag TAG` or `--id ID`; when stdin is interactive, GTR prompts for a record, otherwise it fails with choices. By default uninstall removes recorded links and shortcuts that still point into the app's directory (a launcher replaced by another tool is kept and reported in a note), runs `pipx uninstall` first when a pipx app name is recorded (a failure stops the uninstall with nothing removed), and removes the whole `APP_DIR/{provider}/{owner}/{repo}/{tag}` directory. Use `--keep-source` to keep destination files while still removing links/shortcuts and pipx installs. Windows installer-like records do not attempt system uninstall yet and report a manual uninstall note.

Use `gtr install --update PATH` or `gtr.update(PATH)` to update from an explicit new source. Trusted update sources must follow `APP_DIR/{provider}/{owner}/{repo}/{new-tag}/{filename}`; for local files outside `APP_DIR`, use `--untrusted --from PROVIDER/OWNER/REPO/NEW_TAG`. In update mode, `--tag` selects the old installed record, `--id` disambiguates records, and GTR prompts on interactive ambiguity. Updates fail if the target tag is already installed, or if a reused launcher name is now taken by a file gtr does not own (checked before anything is removed), uninstall the old record before installing the new source, infer old links best-effort unless new `--link` flags are provided, and reuse the old pipx suffix. `--keep-source` keeps both old destination files and the new source. This milestone supports archives, AppImage, standalone `.exe`, and pipx updates; wheels without pipx, app bundles, and installer-like Windows records are deferred.

Use `gtr list` or `gtr.list_apps()` to inspect downloaded and installed apps under `APP_DIR`. The default view scans `APP_DIR/{provider}/{owner}/{repo}/{tag}` for known providers (other directories in `APP_DIR`, such as software gtr did not download, are ignored) and overlays install metadata; each tag directory is one downloaded item with top-level content counts, and each installed metadata record is shown as a separate starred row. Use `gtr list --installed` to show metadata-installed records only, including records whose destination is missing. Human output uses Rich panels grouped by provider, owner, and repo; add `--yaml` for the same grouped structure as data (a `providers` list, each with `name` and `owners`).

Use `gtr install --untrusted --from PROVIDER/OWNER/REPO/TAG PATH` to install a local file outside the downloaded layout. `--from` is a release target with a tag and no selector; it determines the destination `APP_DIR/{provider}/{owner}/{repo}/{tag}`, and slash-containing tags replace `/` with `-` only for the directory name. Nested owners are stored in one directory with `~` between their groups, so `--from direct/acme/tools/cli/-/1.0` installs into `APP_DIR/direct/acme~tools/cli/1.0`; records, `gtr list`, and messages show the owner as `acme/tools`, and `gtr install APP_DIR/direct/acme~tools/cli/1.0/FILE` reads it back. Owners cannot contain `~`.

#### Apps without a forge

Apps published outside a supported forge (SourceForge, a vendor website, a file-sharing link) use the built-in `direct` provider. Download the file yourself, then install it with `OWNER` as the publisher and `REPO` as the app name:

```sh
gtr install --untrusted --from direct/acme/tool/1.2 \
  --origin https://sourceforge.net/projects/tool/files/tool-1.2.AppImage ./tool-1.2.AppImage
gtr install --update --untrusted --from direct/acme/tool/1.3 ./tool-1.3.AppImage
gtr uninstall tool
```

`direct` apps live in `APP_DIR/direct/{owner}/{repo}/{tag}` and update, uninstall, and list like any other provider. gtr cannot download them: `gtr download direct/...` and `gtr install -D direct/...` fail and show the install command to use. A configuration entry named `direct` never defines a custom provider.

#### Install origin

Every install record has an optional `origin` saying where the file came from. Pass `--origin TEXT` (a URL, or a short description such as `sourceforge` or `USB stick from vendor`) to any local install, including `--untrusted`, `--update`, and `--confirm`. `install -D` records the downloaded asset or source archive URL itself and rejects `--origin`; for `.deb`/`.rpm` handoffs, the printed `--confirm` command carries that URL as `--origin`. Updates record only the origin of the new version; the old one is never carried over. `gtr list --installed` shows `from=HOST` for URL origins and the text otherwise; `--yaml` shows the full value. The origin is informational: gtr never fetches it. Records written before this field existed show no origin.

Link creation creates command launchers (symlinks, or `NAME.cmd` wrappers on Windows) in the launcher directory and user-menu shortcuts for the current platform. The launcher directory is `BIN_DIR` from the configuration when set, else `$XDG_BIN_HOME`, else `~/.local/bin` (`%USERPROFILE%\.local\bin` on Windows), the same directory pipx and uv use. Use repeatable `--link NAME:PATH` to create exact links and skip auto-detection. If no link option is provided and stdin is a TTY, gtr lists the detected executables, asks which ones get launchers, and then asks each launcher name, proposing the repository name (or `REPO-STEM` when several are selected); Enter accepts the proposal, and an invalid, repeated, or taken name is asked again. Each launcher gets a user-menu shortcut of the same name, and the install output lists both. Non-interactive installs create no links; use `--no-links` to skip link creation entirely. Updates reuse the old launcher names without asking.

Because the launcher directory is shared, gtr never overwrites a file there. All launcher and shortcut names are checked before any is created; if one is taken (including by a broken link), the install fails naming the file, creates no launchers, keeps the source, and removes the files it extracted, so you can retry with another `--link NAME:PATH` or `--no-links`.

Use `gtr ensurepath` or `gtr.ensure_path()` to ensure the launcher directory is available on `PATH` (many Linux distributions already include `~/.local/bin`; macOS and Windows do not). On Linux and macOS, GTR detects the current shell and appends to the matching user shell file. On Windows, GTR updates the current user's PATH registry entry and falls back to the PowerShell profile if registry updates are unavailable.

### Installation safety

`gtr install` accepts local paths; with `-D` it downloads a release target or URL into `APP_DIR` first.
Check what `-D` would pick with `--dry-run`, especially on Windows, where installer-like assets execute.
`--untrusted` permits sources outside the downloaded layout; it is not a sandbox.
Only install assets you trust: Windows installer-like assets execute programs.
gtr never runs `sudo`; `.deb`/`.rpm` installs happen only when you run the printed package manager command,
and package installation scripts then run as root.
Updates uninstall the old record before installing the replacement and have no automatic rollback.
Uninstall normally removes the entire recorded repo/tag directory; `--keep-source`
preserves destination files but still removes launchers, metadata, and pipx apps.

## Configuration

Configuration is managed by Confease in the platform's standard locations:

- **User file** (editable): `conf.yaml` in the per-user config directory, e.g.
  `~/.config/gtr/conf.yaml` on Linux and macOS (or `$XDG_CONFIG_HOME/gtr/conf.yaml`);
  Windows uses its native per-user config directory.
- **System files** (read-only): `gtr/conf.yaml` in each `$XDG_CONFIG_DIRS` entry
  (default `/etc/xdg/gtr/conf.yaml`), useful for machine-wide settings.

Precedence is user file > system files > built-in defaults.
`gtr config --yaml` prints the resolved user path. `token` may be null;
unauthenticated requests are still attempted when possible. Set a token to raise
rate limits and to reach private repositories.

Use `gtr config` to open the user file in Confease's embedded terminal editor,
including malformed files that need repair. An interactive terminal is required.
Press **F2/F3** to validate and save or **Ctrl-Q** to cancel without changing the file.
When the file is missing, the editor opens with the built-in defaults as comments;
uncomment a setting (and its parent section) to override it. The file is created
only on acceptance. Defaults are not copied into an existing file.
The command reports the configuration path on return; `--yaml` returns only
`path`, not configuration values or an assertion that changes were saved.

```yaml
APP_DIR: ~/.gtr
BIN_DIR: null      # launcher directory; null means $XDG_BIN_HOME, else ~/.local/bin
github:
  token: null
gitlab:
  token: null
gitea:
  token: null
assets:
  linux:
    preferred_extensions: []
    preferred_variants: []
  windows:
    preferred_extensions: []
    preferred_variants: [msvc]
  macos:
    preferred_extensions: []
    preferred_variants: []
```

### Asset preferences

`assets.<os>` holds per-OS preferences for platform-based asset selection (`linux`, `windows`, or `macos`; the target OS chooses the list, so `--os windows` uses the Windows one):

- `preferred_extensions`: asset kinds tried in order, as if each were `--ext`. The first kind that fits this machine wins; when none fits, selection works as without preferences. Kinds not installable on that OS (such as `.exe` under `linux`) are ignored and shown by `--dry-run`. Under `linux`, `.deb` and `.rpm` entries are allowed and are skipped (with a `--dry-run` note) unless this machine's distribution supports them; see [System packages](#system-packages-deb-and-rpm).
- `preferred_variants`: words that only break ties, matched against whole words in asset names. The default `windows.preferred_variants: [msvc]` picks the MSVC build when a release ships both `gnu` and `msvc` Windows builds.

```yaml
assets:
  linux:
    preferred_extensions: [.AppImage, .tar.gz]   # case-insensitive
  windows:
    preferred_extensions: [.msi, .zip]
    preferred_variants: [msvc]
```

Values are case-insensitive. Unknown OS sections or keys (for example a misspelled `prefered_extensions`) are rejected with an error naming the key. `--dry-run` reports which preference decided the selection.

### Custom providers

Custom providers are arbitrary top-level entries with `url` and `provider` keys.
None is defined by default; add one for each self-hosted instance, such as a GitHub
Enterprise server:

```yaml
corp:
  url: https://ghe.example.com
  provider: github          # github, gitlab, or gitea
  api_url: null             # optional; default url + /api/v3 (github), /api/v4 (gitlab), /api/v1 (gitea)
  token: null               # this instance's token
```

The entry name (`corp`) is the provider name: it starts release targets
(`corp/OWNER/REPO/TAG`) and names the `APP_DIR/corp/...` directory and install
records, so it must be a valid directory name without `.` (YAML keys with dots nest).
`provider` must be `github`, `gitlab`, or `gitea`; other values fail naming the entry.
`url` may include a path for instances served under a sub-path
(`https://example.com/forge`); URLs under it resolve to this provider, the longest
matching path winning. Scheme, host, and port must match.

Custom providers with `provider: github` are GitHub Enterprise instances, and custom
providers with `provider: gitlab` are self-managed GitLab instances (API at
`url/api/v4`): downloads, `install -D`, updates, `tag`, `release`, and `track` work like
on github.com and gitlab.com. Gitea providers parse targets and URLs, but their
operations are not implemented yet. `--untrusted --from` accepts every custom provider.

```yaml
gnome:
  url: https://gitlab.gnome.org
  provider: gitlab
  token: null
```

A URL on a host without a provider fails with an entry to add, for example
`gtr download https://gitlab.gnome.org/GNOME/gtk` suggests
`gnome: {url: https://gitlab.gnome.org, provider: gitlab}`.

### Tokens

Each provider instance has its own token: `github.token` for github.com,
`gitlab.token` for gitlab.com, `gitea.token` for gitea.com, and `NAME.token` for a
custom provider `NAME`. gtr sends a token only to its own instance's web and API
hosts (for github.com, `github.com` and `api.github.com`; for gitlab.com, `gitlab.com`), never to other hosts or to
the download hosts that release files redirect to.

Release assets and source archives download through the provider API, so with a
token that grants access, private repositories download like public ones. Downloaded
file names and install records still use the browser URLs (`.../releases/download/...`,
`.../archive/refs/tags/TAG.zip`). Each download costs one API request, which counts
against the rate limit (60 requests per hour without a token on github.com).

## Documentation

## License
