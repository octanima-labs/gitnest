# gitnest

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

```sh
pipx install gitnest
```

This installs the `gitnest` command; the Python package is `gitnest` (`import gitnest`).

## Usage

### Library usage

```python
from gitnest import Github, Platform, Remote, ensure_path, install, install_from_url, list_apps, switch, uninstall, update
from gitnest.remotes import remote_for


my_repo = Github(owner='owner', repo='repo')  # github.com
corp_repo = remote_for('corp', 'owner', 'repo')  # a configured GitHub Enterprise provider

remote = Remote.parse_url(url) # Deduce provider instance, owner, and repo.

my_repo.list_releases()
my_repo.list_tags()
download = my_repo.download_asset()  # latest release, asset for this machine
download = my_repo.download_asset(tag='v1.0.0', ext='.tar.gz', filters=['musl'])
download = my_repo.download_asset(platform=Platform('macos', 'arm64'))
install(download)
update(download)  # installs beside the old version and makes it active
switch('repo', 'v1.0.0')  # roll back: the launchers run v1.0.0 again
uninstall('repo', yes=True)  # every installed version
install_from_url('github/owner/repo')  # download + install in one step (URLs work too)
Remote.parse_target('github/owner/repo/v1.0.0/.tar.gz')  # release target -> provider, repo, tag, selector
list_apps()
ensure_path()
```

Library calls print nothing and show no progress. gitnest reports its steps through
the standard `logging` module under the `gitnest` logger (a `NullHandler` keeps it
silent by default); configure logging to see them.

Front ends that own the terminal use these hooks, so gitnest never reads stdin or
writes to the terminal under them:

```python
from gitnest import check_install_source, install, install_from_url, resolve_install_url, resolution_names, ui
from gitnest.remotes import parse_from_target

def choose(destination, executables, repo):  # instead of the terminal question
    return [(repo, executables[0])]          # (launcher name, executable) pairs; [] for none

with ui.use_reporter(my_reporter):  # progress(), spinner(), process_output(): see gitnest.ui.Reporter
    plan = resolve_install_url('github/owner/repo')               # what would be installed
    install_from_url('github/owner/repo', choose_links=choose,
                     expect_asset=resolution_names(plan)[0])      # exactly that, or ValueError
    source = check_install_source('tool.AppImage', untrusted=True,
                                  **dict(zip(('provider', 'owner', 'repo', 'tag'),
                                             parse_from_target('direct/acme/tool/1.2'))))
    install(source.path, untrusted=True, provider=source.provider, owner=source.owner,
            repo=source.repo, tag=source.tag, choose_links=choose)
```

A cancellable download raises `gitnest.ui.Cancelled` once the reporter's progress
handle reports `cancelled`; no partial file is left and nothing is recorded.

### CLI usage

Start with help, then explore a command:

```sh
gitnest --help
gitnest download --help
gitnest install --help
gitnest tag get --help
```

For example, install an app, inspect a repository's latest release, or list installed apps:

```sh
gitnest install -D github/astral-sh/uv
gitnest release latest github/astral-sh/uv
gitnest list --installed
```

The release lookup uses the provider's API and requires network access.
In the reference below, uppercase values such as `OWNER`, `TAG`, and `PATH`
are placeholders for your repository, version, or local path. `TARGET` is a
[release target](#release-targets) such as `github/OWNER/REPO/v1.0.0` or a URL.

```text
gitnest track COMMIT_URL [COMMIT_URL ...]
gitnest track --repo PROVIDER/OWNER/REPO SHA [SHA ...]
gitnest track --output commits.csv COMMIT_URL [COMMIT_URL ...]

gitnest tag list PROVIDER/OWNER/REPO|URL
gitnest tag latest PROVIDER/OWNER/REPO|URL
gitnest tag get PROVIDER/OWNER/REPO/TAG|URL

gitnest release list PROVIDER/OWNER/REPO|URL
gitnest release latest PROVIDER/OWNER/REPO|URL
gitnest release get PROVIDER/OWNER/REPO/TAG|URL

gitnest download [SELECTION] TARGET
gitnest install -D|--download [SELECTION] [-k|--keep-source] [-l|--link NAME:PATH ... | --no-links] TARGET
gitnest install --update -D|--download [SELECTION] [--tag TAG] [--id ID] TARGET
gitnest install [-k|--keep-source] [-l|--link NAME:PATH ... | --no-links] PATH
gitnest install -u|--untrusted --from PROVIDER/OWNER/REPO/TAG [--origin TEXT] \
  [-l|--link NAME:PATH ... | --no-links] PATH
gitnest install --venv PATH PATH_TO_WHEEL.whl
gitnest install --pipx [--suffix SUFFIX] PATH
gitnest install --update [-k|--keep-source] [--tag TAG] [--id ID] PATH
gitnest install --update --untrusted --from PROVIDER/OWNER/REPO/NEW_TAG \
  [--origin TEXT] [--tag TAG] [--id ID] PATH
gitnest install --confirm [-k|--keep-source] [--untrusted --from PROVIDER/OWNER/REPO/TAG] PACKAGE.deb|PACKAGE.rpm
gitnest uninstall [-k|--keep-source] [-y|--yes] [--tag TAG] [--id ID] [--confirm] NAME
gitnest switch [--id ID] [-l|--link NAME:PATH ...] NAME TAG
gitnest list [-i|--installed]
gitnest clean [--dry-run] [-y|--yes] [NAME [--tag TAG]]

gitnest ensurepath
gitnest config
gitnest [--yaml] --version
gitnest                     (interactive interface; terminal only)

SELECTION: [--ext EXT] [--os OS] [--arch ARCH] [--asset-name SUBSTR ...] [--dry-run]
```

Use `--yaml` for structured output. For nested `tag` and `release` commands,
place it before the action, not after it:

```sh
gitnest tag --yaml latest github/astral-sh/uv
gitnest release --yaml get github/astral-sh/uv/0.5.0
gitnest list --installed --yaml
```

`tag` and `release` take one `TARGET`, a [release target](#release-targets) or a
URL, never a selector. `get` needs a tag (`github/OWNER/REPO/TAG`, or a URL such as
`/releases/tag/TAG` or `/tree/TAG`) and matches it exactly (`v1.2.0` is not
`1.2.0`); `list` and `latest` take the repository only. `track` takes commit
URLs, or commit IDs with `--repo PROVIDER/OWNER/REPO`.

> **Breaking change:** `tag`, `release`, and `track` no longer accept `--owner`,
> `--url`, or (for `tag`/`release`) `--repo`. Write `gitnest release get github/OWNER/REPO/TAG`
> instead of `--owner OWNER --repo REPO TAG`, and `gitnest track --repo github/OWNER/REPO SHA`.

`--yaml` also works before the top-level command (`gitnest --yaml list`). The
documented fields of every YAML document, their stability rule, and the exit
statuses are in [YAML output](#yaml-output).
`track --output PATH` writes CSV **and** prints results; an existing CSV is overwritten.

### Interactive interface

Run `gitnest` without a command in a terminal to open the interactive interface:

```sh
gitnest
```

It lists the apps in `APP_DIR`, installed or downloaded only, grouped by provider
and owner as `gitnest list` groups them. For the selected app it shows every version,
newest installed first and then downloaded-only versions, with its state
(`● active`, `○ installed`, `↓ downloaded`, or `✗ missing` when the install
directory is gone), kind, release channel, and origin; the details below the
table add the launchers, path, and install ID. Warnings such as an interrupted
switch appear on top with the `gitnest switch` command that completes it.

| Key | Action |
| --- | --- |
| ↑ ↓, Tab | Move in the app tree or version table; Tab changes pane |
| Enter or `s` | Switch to the selected version (`gitnest switch`) |
| `u` | Uninstall the selected version (`gitnest uninstall NAME --id ID`) |
| `U` | Uninstall the app, every installed version (`gitnest uninstall NAME -y`) |
| `x` | Delete the selected downloaded-only version (`gitnest clean NAME --tag TAG -y`) |
| `c` | Clean the app's unused downloads (`gitnest clean NAME -y`) |
| `i` | Open the install panel, prefilled with the selected app |
| `/` | Filter apps by any part of `PROVIDER/OWNER/REPO`; Escape clears it |
| `r` | Refresh from `APP_DIR` |
| `?` | Show every key |
| `q` | Quit |

Every action follows the rules of the matching command and reports the same
result. Uninstalling and deleting ask for confirmation first, listing the
versions or the paths and sizes they remove. Switching when no version is active
asks which executables get launchers and their names. A system package version
shows its remove-and-confirm command, which you can copy (through the terminal
clipboard, OSC 52) and run in a shell, and a confirm action that checks the
package is gone. Operations run in the background: the interface stays
responsive, shows the running operation, and starts no other until it ends.
gitnest's messages appear in the Messages pane; failures show the error and its
notes and leave the interface open.

#### Install panel

`i` opens the install panel. It has two modes:

- **Release target**: a target or URL, as `gitnest install -D` takes, with options for
  pre-releases, asset kind (`--ext`), asset-name filters (`--asset-name`, space
  separated, `^` excludes), pipx and its suffix, keeping the source, and ignoring
  the platform. A `direct/...` target switches to local file mode, since direct
  apps are downloaded manually.
- **Local file**: a file path, the release it belongs to (`PROVIDER/OWNER/REPO/TAG`,
  as `--untrusted --from`; empty for files inside `APP_DIR`), and an optional
  origin (`--origin`).

Enter in a field (or Check) checks without downloading or changing anything, like
`--dry-run`: the release, channel, platform, every asset with its status and
reason, and the preference that decided. When several assets fit equally, pick one
with Enter in the list. Editing anything clears the result until the next check.
The check then offers only what fits:

| Situation | Actions |
| --- | --- |
| The app is not installed | Download, Install |
| Other versions are installed | Download, Update (install beside and make it active), Install side by side (inactive); pipx and system packages offer Update only |
| The checked tag is installed but inactive | Download, Switch |
| The checked tag is installed and active | a notice, no action |
| Nothing fits | the reasons, no action |

Actions install exactly the checked asset; if the release changed since the check
(for example a new latest release), gitnest refuses before downloading and asks for a
new check. A new install asks which executables get launchers, as the CLI does;
choosing none installs without launchers. Downloads show size and speed and can be
cancelled with Escape or Cancel, leaving no partial file and no record; extraction
and running processes are shown but cannot be cancelled. The output of pip, pipx,
and installers goes to the Messages pane. A `.deb` or `.rpm` is downloaded and the
panel shows the install-and-confirm command, with Copy and Confirm install (which
records the package once the package manager installed it); gitnest never runs `sudo`.
Results and failures (with the kept download and the retry command) appear in the
panel, and the app list then selects the app.

The interface needs stdin and stdout on a terminal, works in 80×24, and honors
`NO_COLOR`. Without a terminal, or with `--yaml`, `gitnest` without a command stays
a usage error (exit status 2), so scripts and programs keep using the commands.

### Output, progress, and verbosity

stdout carries data only: `track`, `tag`, `release`, and `list` results, the
`--dry-run` report, and every `--yaml` document. Everything else goes to stderr:
status messages (selected asset, download, install result, created launchers
and shortcuts, notes), warnings such as the `.deb`/`.rpm` handoff command,
errors, and interactive questions. Messages appear when each step happens, with
a level prefix: `[*]` information, `[+]` success, `[-]` warning, `[!]` error.
So `gitnest install --yaml -D ... > result.yaml` stays a valid YAML document even
when gitnest asks which executables get launchers.

When stderr is a terminal, gitnest shows a progress bar with size, speed, and
remaining time while downloading and extracting, and a spinner while it queries
a provider API, runs pipx, or removes an app directory. Redirected stderr gets the
messages without progress indicators, one line per message.

`-q/--quiet` shows only warnings, errors, and questions, without progress
indicators; `-v/--verbose` adds debug detail such as requested URLs and written
or removed files. Both work before or after the command name
(`gitnest -q install ...` or `gitnest install -q ...`) and cannot be combined.

### YAML output

`--yaml` turns gitnest into a CLI API for other programs. This reference describes
**YAML schema 2**. Check it once per session with `gitnest --yaml --version`:

```sh
$ gitnest --yaml --version
version: 0.4.0
yaml_schema: 2
```

`gitnest --version` alone prints `gitnest 0.4.0`.

Schema 2 (gitnest 0.4.0) changed the [Update result](#update-result) and the
[Uninstall result](#uninstall-result) for [installed versions](#installed-versions):
updates report a `switch` and the `removed` versions instead of `old_tag`,
`old_install_id`, and `uninstall`, and uninstall reports one `removed` entry per
version plus the `promoted` version. It added the [Switch result](#switch-result),
the [Removed version](#removed-version), and `active` in [List item](#list-item).

**Stability rule.** Every `--yaml` document belongs to one numbered schema.
Within a schema number, later gitnest releases keep every field documented below
with the same name, nesting, type, and meaning. A release may add fields without
changing the number. Renaming, removing, retyping, or changing the meaning of a
documented field raises the schema number, and the changelog lists that release
as breaking. Fields this reference does not list (for example `process_id`,
`pipx_process_id`, `verified_paths`, or an asset's `id` and timestamps) are
informational and can change in any release.

**Outcomes.** The exit status is the outcome:

| Exit | Meaning | stdout |
|---|---|---|
| `0` | Success, including a `.deb`/`.rpm` handoff that records nothing | Exactly one YAML document |
| `1` | Command failure | Empty; the error goes to stderr |
| `2` | Usage error | Empty; the usage text goes to stderr |
| `130` | Interrupted (Ctrl-C) | Empty |

A system-package handoff is recognized by the `handoff` key in the
`install -D` and `uninstall` documents, not by the exit status. To run the
privileged step with your own tooling, install `download.path` (or remove
`handoff.package_name`) with `handoff.package_manager`, then run
`handoff.confirm_command`.

**Notation.** `a.b` is key `b` inside mapping `a`; `a[].b` is key `b` in each
item of list `a`; the items of a list document are `[]`. Documented keys are
always present unless the table says otherwise, and their value may be `null`
where the type says so. Paths are absolute path strings; dates are ISO 8601
strings as the provider reports them.

#### Version

`gitnest --yaml --version` (or `gitnest --version --yaml`): a mapping.

| Key | Type | Description |
|---|---|---|
| `version` | string | The gitnest version, such as `'0.4.0'` |
| `yaml_schema` | integer | The schema number of every `--yaml` document |

#### Commits

`gitnest track --yaml ...`: a list with one item per commit.

| Key | Type | Description |
|---|---|---|
| `[].sha` | string | Full commit ID |
| `[].message` | string | Commit message |
| `[].date` | string | Commit date |

#### Tags

`gitnest tag --yaml list|latest|get TARGET`: a list with one item per tag (one for `latest` and `get`).

| Key | Type | Description |
|---|---|---|
| `[].name` | string | Tag name |
| `[].sha` | string | Commit ID the tag points to |
| `[].url` | string | URL of the tagged commit (API URL on GitHub, web page on GitLab) |

#### Releases

`gitnest release --yaml list|latest|get TARGET`: a list (one item for `latest` and
`get`) whose items are [Release](#release) mappings, so `[].tag_name` is each
release's tag.

#### Release

A release, as found in [Releases](#releases) items and the `release` key of [Download](#download).

| Key | Type | Description |
|---|---|---|
| `id` | integer or null | Provider release ID; `null` on GitLab |
| `tag_name` | string | Release tag |
| `name` | string or null | Release title |
| `url` | string | Release page URL |
| `created_at` | string or null | Creation date |
| `published_at` | string or null | Publication date |
| `classification` | string | `stable`, `prerelease`, `draft`, or `upcoming` |
| `assets` | list | Release files; each item is an [Asset](#asset) |

#### Asset

A release file.

| Key | Type | Description |
|---|---|---|
| `name` | string | File name, used for selection and saving |
| `size` | integer or null | Size in bytes; `null` on GitLab |
| `download_url` | string | Browser download URL |
| `content_type` | string or null | MIME type reported by the provider |
| `label` | string or null | Provider display label when it differs from `name` |

#### Selection inputs

The inputs used to choose an asset, as stored in install records.

| Key | Type | Description |
|---|---|---|
| `os` | string or null | Target OS: `linux`, `windows`, or `macos` |
| `arch` | string or null | Target architecture, such as `x86_64` or `arm64` |
| `libc` | string or null | Linux libc: `gnu` or `musl` |
| `ext` | string or null | Requested asset kind, such as `.tar.gz` |
| `filters` | list of strings | `--asset-name` filters |
| `pattern` | string or null | Asset-name pattern from the release target |
| `source_url` | string or null | URL or release target the user installed from |
| `channel` | string or null | `stable` or `prerelease`; `null` in records written before channels (read as stable) |

#### Download

`gitnest download --yaml TARGET`: a mapping.

| Key | Type | Description |
|---|---|---|
| `path` | path | The saved file |
| `filename` | string | File name |
| `tag_name` | string | Release tag |
| `source` | string | `asset` or `archive` (source archive) |
| `source_url` | string | Browser URL of the file |
| `size` | integer | Size in bytes |
| `reused` | boolean | `true` when an existing file was kept instead of downloaded |
| `selection` | mapping or null | [Selection inputs](#selection-inputs) |
| `release` | mapping | The [Release](#release) |
| `asset` | mapping or null | The [Asset](#asset); `null` for a source archive |

#### Dry-run report

`gitnest download --yaml --dry-run TARGET` and `gitnest install --yaml -D --dry-run TARGET`: a mapping.

| Key | Type | Description |
|---|---|---|
| `release` | string | Release tag |
| `channel` | string or null | `stable` or `prerelease` |
| `platform` | mapping or null | Target platform; `null` when the target names a file |
| `platform.os` | string | Target OS |
| `platform.arch` | string | Target architecture |
| `platform.libc` | string or null | Linux libc |
| `ext` | string or null | Requested asset kind |
| `pattern` | string or null | Asset-name pattern |
| `filters` | list of strings | `--asset-name` filters |
| `result` | string | `selected`, `exact`, `source_archive`, `ambiguous`, or `no_match` |
| `selected` | string or null | Name of the asset that would be downloaded |
| `candidates` | list of strings | Assets that fit; several mean `ambiguous` |
| `source_url` | string or null | Source archive URL when `result` is `source_archive` |
| `preference` | string or null | Preferred extension that decided the selection |
| `variant` | string or null | Preferred variant that broke a tie |
| `ignored_preferences` | list of strings | Preferences for other operating systems |
| `preference_notes` | list of strings | Preferences skipped on this machine, with the reason |
| `assets` | list | Every release asset with its decision |
| `assets[].name` | string | Asset name |
| `assets[].label` | string or null | Provider display label |
| `assets[].status` | string | `selected`, `candidate`, or `excluded` |
| `assets[].reason` | string or null | Why the asset was excluded |

#### Download and install

`gitnest install --yaml -D TARGET` (also with `--update`): a mapping with `download`
and exactly one of `install`, `update`, or `handoff`.

| Key | Type | Description |
|---|---|---|
| `download` | mapping | Always present |
| `download.path` | path | The downloaded file; for a handoff, the package to install |
| `download.filename` | string | File name |
| `download.tag` | string | Release tag |
| `download.source` | string | `asset` or `archive` |
| `download.source_url` | string | Browser URL of the file, recorded as the install origin |
| `download.size` | integer | Size in bytes |
| `download.reused` | boolean | `true` when an existing file was kept |
| `download.selection` | mapping or null | [Selection inputs](#selection-inputs) |
| `install` | mapping | Present for a new install: the [Install result](#install-result) |
| `update` | mapping | Present for an update: the [Update result](#update-result) |
| `handoff` | mapping | Present when a `.deb`/`.rpm` was selected: the [Handoff](#handoff); nothing is recorded |

#### Install result

`gitnest install --yaml PATH` and `gitnest install --yaml --confirm PATH`: a mapping.

| Key | Type | Description |
|---|---|---|
| `source_path` | path | The installed file |
| `destination` | path | The `APP_DIR/PROVIDER/OWNER/REPO/TAG` directory |
| `extracted_paths` | list of paths | Top-level extracted files and directories |
| `kind` | string | `archive`, `appimage`, `windows_executable`, `windows_installer`, `app_bundle`, `python_wheel`, `pipx`, or `system_package` |
| `executable_paths` | list of paths | Executables that got launchers |
| `link_paths` | list of paths | Launchers created in the launcher directory |
| `shortcut_paths` | list of paths | User-menu shortcuts |
| `notes` | list of strings | Result notes |
| `keep_source` | boolean | Whether `--keep-source` was given |
| `source_removed` | boolean | `true` when the source file was deleted |
| `exit_code` | integer or null | Exit status of the installer, pip, or pipx process |
| `success_verified` | boolean | `true` when an installer's success was verified |
| `pipx_name` | string or null | pipx app name (package name plus suffix) |
| `pipx_suffix` | string or null | pipx `--suffix` |
| `package_name` | string or null | System package name (`system_package` only) |
| `package_version` | string or null | System package version |
| `package_manager` | string or null | `apt`, `dnf`, or `zypper` |
| `venv` | path or null | Virtual environment of a `python_wheel` install |

#### Update result

`gitnest install --yaml --update PATH`, and `update` in [Download and install](#download-and-install): a mapping.

| Key | Type | Description |
|---|---|---|
| `provider` | string | Provider name |
| `owner` | string | Owner; nested groups joined with `/` |
| `repo` | string | Repository |
| `new_tag` | string | Installed tag |
| `install` | mapping | The new version's [Install result](#install-result); its launchers come through `switch` |
| `switch` | mapping or null | The [Switch result](#switch-result) that made the new version active; `null` when nothing switched (`--no-links`, no active version, or a pipx update) |
| `removed` | list | Versions the update removed, each a [Removed version](#removed-version): the oldest beyond `KEEP_VERSIONS`, or the replaced pipx version |
| `notes` | list of strings | Update notes |

#### Switch result

`gitnest switch --yaml NAME TAG`, `switch` in [Update result](#update-result), and `promoted` in [Uninstall result](#uninstall-result): a mapping.

| Key | Type | Description |
|---|---|---|
| `provider` | string | Provider name |
| `owner` | string | Owner; nested groups joined with `/` |
| `repo` | string | Repository |
| `tag` | string | Tag of the now active version |
| `install_id` | string | Record ID of the now active version |
| `previous_tag` | string or null | Tag of the previously active version; `null` when none was |
| `previous_install_id` | string or null | Record ID of the previously active version |
| `link_paths` | list of paths | Launchers the active version owns |
| `shortcut_paths` | list of paths | User-menu shortcuts the active version owns |
| `notes` | list of strings | Switch notes |

#### Uninstall result

`gitnest uninstall --yaml NAME` (also with `--confirm`): a mapping.

| Key | Type | Description |
|---|---|---|
| `name` | string | `NAME` as given |
| `provider` | string | Provider name |
| `owner` | string | Owner; nested groups joined with `/` |
| `repo` | string | Repository |
| `removed` | list | One [Removed version](#removed-version) per version, including system package handoffs that keep their record |
| `promoted` | mapping or null | The [Switch result](#switch-result) when the active version was removed and another became active; otherwise `null` |
| `notes` | list of strings | Result notes, such as why no version could be promoted |

#### Removed version

One installed version removed by `uninstall`, an update, or `KEEP_VERSIONS`.

| Key | Type | Description |
|---|---|---|
| `tag` | string | Installed tag |
| `install_id` | string | Record ID |
| `destination` | path | The record's directory |
| `keep_source` | boolean | Whether `--keep-source` was given |
| `removed_paths` | list of paths | Removed launchers, shortcuts, and directories |
| `kept_paths` | list of paths | Paths left in place, with a note |
| `missing_paths` | list of paths | Recorded paths that were already gone |
| `pipx_name` | string or null | pipx app that was uninstalled |
| `metadata_removed` | boolean | `true` when the record was deleted; `false` for a handoff |
| `notes` | list of strings | Result notes |
| `handoff` | mapping or null | For a `system_package` record without `--confirm`: the [Handoff](#handoff); the record is kept |

#### Handoff

A system package step left to the user or the calling program.

| Key | Type | Description |
|---|---|---|
| `package_manager` | string | `apt`, `dnf`, or `zypper` |
| `package_name` | string or null | Package to remove; set in uninstall handoffs, `null` in install handoffs |
| `command` | string | The package manager step joined with `&&` to `confirm_command` |
| `confirm_command` | string | The `gitnest install --confirm` or `gitnest uninstall --confirm` command alone |

#### App list

`gitnest list --yaml` and `gitnest list --installed --yaml`: a mapping grouped by provider, owner, repository, and tag.

| Key | Type | Description |
|---|---|---|
| `app_dir` | path | `APP_DIR` |
| `installed_only` | boolean | `true` with `--installed` |
| `providers` | list | Providers with apps |
| `providers[].name` | string | Provider name |
| `providers[].owners[].name` | string | Owner; nested groups joined with `/` |
| `providers[].owners[].repos[].owner` | string | Owner |
| `providers[].owners[].repos[].name` | string | Repository |
| `providers[].owners[].repos[].tags[].name` | string | Tag directory name |
| `providers[].owners[].repos[].tags[].path` | path or null | Tag directory |
| `providers[].owners[].repos[].tags[].items` | list | Each item is a [List item](#list-item) |

#### List item

A downloaded tag directory, or an installed record.

| Key | Type | Description |
|---|---|---|
| `name` | string | Tag directory name or installed tag |
| `kind` | string | Install kind for records; for downloads the content kind, `mixed`, or `directory` |
| `path` | path or null | Tag directory or install destination |
| `installed` | boolean | `true` for installed records |
| `missing` | boolean | `true` when an installed record's destination is gone |
| `install_id` | string or null | Record ID |
| `source_path` | path or null | Recorded source file |
| `destination` | path or null | Install destination |
| `content_counts` | mapping or null | Downloaded files per kind (downloads only) |
| `selection` | mapping or null | Recorded [Selection inputs](#selection-inputs) |
| `package_name` | string or null | System package name |
| `package_version` | string or null | System package version |
| `package_manager` | string or null | `apt`, `dnf`, or `zypper` |
| `origin` | string or null | Where the installed file came from |
| `active` | boolean | `true` for an installed version that owns launchers or shortcuts; `false` for downloads |

#### Clean result

`gitnest clean --yaml` (also with `--dry-run`): a mapping.

| Key | Type | Description |
|---|---|---|
| `dry_run` | boolean | `true` with `--dry-run`: nothing was deleted |
| `paths` | list | Deleted paths, or with `--dry-run` the paths that would be deleted |
| `paths[].path` | path | An unused tag directory or a partial download (`*.part`) |
| `paths[].size` | integer | Bytes of the regular files it holds |
| `freed` | integer | Total bytes deleted; `0` with `--dry-run` |

#### PATH setup

`gitnest ensurepath --yaml`: a mapping.

| Key | Type | Description |
|---|---|---|
| `target_path` | path | The launcher directory |
| `changed` | boolean | `true` when gitnest changed the PATH setup |
| `already_configured` | boolean | `true` when the directory was already on PATH |
| `method` | string | `environment`, `shell_file`, `powershell_profile`, or `windows_registry` |
| `modified_path` | path or null | Changed shell startup file or PowerShell profile |
| `registry_key` | string or null | Changed Windows registry key |
| `notes` | list of strings | Result notes |

#### Config path

`gitnest config --yaml`: a mapping.

| Key | Type | Description |
|---|---|---|
| `path` | path or null | The user configuration file |

### Errors and exit codes

`gitnest track URL` requires a commit URL such as
`https://github.com/OWNER/REPO/commit/SHA`, not the repository homepage.
Alternatively, pass a commit ID with `gitnest track --repo github/OWNER/REPO SHA`.

When a provider rejects a request, the error names the provider instance and the
likely cause: a missing owner, repository, or tag (tags match exactly; private
repositories also need a token), a rejected token, or an exhausted rate limit,
with the token key to set (`github.token`, or `NAME.token` for a custom provider).

Command failures print `[!] ...` to stderr without a Python traceback (shown
with `--verbose`), followed by hints such as the kept download and the retry
command, including when `--yaml` is used. Exit codes are `0` for success/help,
`1` for command failures, `2` for argument-parser errors, and `130` for Ctrl-C.
A failed command writes nothing to stdout, even with `--yaml`; see
[YAML output](#yaml-output) for what programs can rely on. An interrupted or failed download leaves no partial file behind, so the next
run downloads it again. Library calls still raise their original exceptions.

### Downloads and installation

Downloads are saved under `APP_DIR/{provider}/{owner}/{repo}/{tag}/{filename}`, for example `~/.gitnest/github/astral-sh/uv/0.5.0/uv-x86_64-unknown-linux-gnu.tar.gz`. `APP_DIR` defaults to `~/.gitnest` on every OS and is managed by gitnest; set `APP_DIR` in the configuration to move it. `{provider}` is `github`, `direct` (see [Apps without a forge](#apps-without-a-forge)), or the name of a configured custom provider, so the same `owner/repo` on two providers never shares a directory. If a tag contains `/`, only the directory name replaces `/` with `-`; API lookups still use the exact tag.

> **Upgrading from gtr:** gitnest was named gtr up to 0.4.0 and does not migrate its data. gtr 0.1.0 to 0.4.0 kept apps in `~/.gtr` and its configuration in `~/.config/gtr/conf.yaml`: either move that file to the gitnest configuration directory and set `APP_DIR: ~/.gtr` in it to keep managing those installs with gitnest, or uninstall them with gtr (`gtr list --installed` shows them) and reinstall them with `gitnest install -D github/OWNER/REPO`. Installs of gtr versions before 0.1.0 (the `~/Apps` default, records in `APP_DIR/.gtr`, launchers in `APP_DIR/bin`) are not read either; uninstall them with that version, then delete leftover files by hand.

#### Release targets

`gitnest download` and `gitnest install -D` take one argument, `TARGET`: a release target or a URL.

```text
PROVIDER/OWNER/REPO[/TAG][/SELECTOR]
```

```sh
gitnest download github/OWNER/REPO                          # latest release, asset for this machine
gitnest download github/OWNER/REPO/v1.2.0                   # release v1.2.0
gitnest download github/OWNER/REPO/.AppImage                # latest release, AppImage kind (like --ext)
gitnest download github/OWNER/REPO/v1.2.0/.zip              # release v1.2.0, .zip kind
gitnest download 'github/OWNER/REPO/v1.2.0/*musl*.tar.gz'   # asset-name pattern (quote it)
gitnest download github/OWNER/REPO/cli/v1.2.0/.zip          # tags may contain '/': tag cli/v1.2.0
```

- `PROVIDER` is required: `github`, or the name of a custom provider in the configuration (custom providers with `provider: github` are GitHub Enterprise instances and work like `github`; `gitlab` is gitlab.com, and custom providers with `provider: gitlab` are self-managed GitLab instances). `gitea` targets parse but their downloads are not implemented yet. `direct` targets fail with the `gitnest install --untrusted --from direct/...` command to use instead.
- Without `TAG`, the target means the latest release.
- Projects in nested groups (GitLab subgroups, or `direct` apps grouped by publisher and product line) end their path with a `-` segment, as GitLab URLs do with `/-/`: `gitlab/GROUP/SUBGROUP/REPO/-/TAG/SELECTOR`. The last segment before `-` is the repository and the others form the owner (`GROUP/SUBGROUP`); `TAG` and `SELECTOR` follow `-` with the usual rules, and `gitlab/GROUP/SUBGROUP/REPO/-` alone means the latest release. Without `-`, the third segment is always the repository, so `gitlab/a/b/c/v1` means repository `b` with tag `c/v1`. Nested owners are accepted for `gitlab`, custom GitLab providers, and `direct`; `github` and `gitea` reject them. `-` works everywhere targets do, including `--from`, `tag`, `release`, and `track --repo`, and `github/OWNER/REPO/-/TAG` equals `github/OWNER/REPO/TAG`.
- `SELECTOR` is the last segment when it starts with `.` (an extension, same as `--ext`) or contains `*`, `?`, or `[` (an asset-name pattern). Everything between the repository and the selector is the tag. Git tag names cannot start a path component with `.` or contain those characters, so this is never ambiguous.
- Patterns match whole asset names, ignoring case. A pattern ending in a known extension (`*musl*.tar.gz`, `*.deb`) also sets the asset kind. Patterns narrow the assets before platform selection, which still applies: use `--os`/`--arch` to pick another platform. Unlike `--ext`, a pattern never falls back to the source archive. `*` alone selects nothing.
- Quote patterns, otherwise your shell may expand them (zsh fails with "no matches found").
- A selector and `--ext` cannot be combined; `--asset-name`, `--os`, and `--arch` can.

URLs are accepted by `download`, `install -D`, `tag`, `release`, and `track` (commit URLs). A URL resolves to `github` or `gitlab` only on `github.com` or `gitlab.com` (with or without `www.`); a URL on any other host resolves to the custom provider whose `url` matches it (see [Custom providers](#custom-providers)), and otherwise fails with the configuration entry to add. GitHub and GitHub Enterprise URLs accept the canonical forms `/commit/SHA`, `/releases/tag/TAG`, `/releases/latest`, `/releases/download/TAG/FILE`, `/archive/refs/tags/TAG.ext`, and `/tree/TAG`. A release asset URL (`/releases/download/TAG/FILE`) downloads exactly that file; an archive URL downloads the source archive. Neither accepts selection options. GitLab URL forms are listed in [GitLab](#gitlab).

#### GitLab

`gitlab/GROUP/PROJECT[/TAG][/SELECTOR]` targets gitlab.com; projects in subgroups use the nested form (`gitlab/GROUP/SUBGROUP/PROJECT/-/TAG`). GitLab URLs may name nested groups before `/-/`, and gitnest accepts these routes after it:

- `releases` and `releases/permalink/latest`: the latest release.
- `releases/TAG`, `tags/TAG`, and `tree/TAG`: release `TAG`.
- `releases/TAG/downloads/FILEPATH` and `releases/permalink/latest/downloads/FILEPATH`: exactly that asset.
- `archive/TAG/FILE`: the source archive.
- `commit/SHA`: for `gitnest track` only.

```sh
gitnest install -D gitlab/gitlab-org/cli                                   # glab, latest release
gitnest download --dry-run https://gitlab.com/gitlab-org/cli/-/releases/v1.135.0
gitnest download 'gitlab/gitlab-org/gitlab-runner/v19.5.5/*x86_64.rpm'
gitnest release --yaml get gitlab/gitlab-org/cli/v1.135.0
```

- GitLab release assets are release links. gitnest names each one after the file it delivers: the last part of its direct asset path, else the file name in its URL, else its label. Patterns, `--asset-name`, and platform selection use that name; the link label (for example `package: RPM x86_64`) is shown by `--dry-run` and in `release --yaml` output.
- Links with a direct asset path, and source archives, download through the GitLab API, so private projects work with a token. Other links download from their own URL; links on other hosts (S3, project websites) never receive the token.
- Source archives come in `.zip`, `.tar.gz`, `.tar.bz2`, and `.tar`, are saved under GitLab's name (`PROJECT-TAG.EXT`), and are the fallback for those kinds when a release has no matching asset.
- "Latest" is the newest stable release (see [Release channels](#release-channels)). GitLab has no pre-release flag, so gitnest treats tags with a pre-release suffix as pre-releases (listed as `prerelease`) and releases dated in the future as upcoming (listed as `upcoming`); with `--pre`, gitnest uses the release GitLab reports as latest.
- GitLab reports no asset sizes: progress uses the server's length, and an existing download is reused without a size check.
- Self-managed GitLab older than 15.4 lacks the latest-release API; use a target with a tag there. Private assets served only through `/-/package_files/ID/download` links need a browser session and cannot be downloaded with a token.

#### Choosing the asset for your machine

For repository, release, and tag targets, `gitnest download` and `gitnest install -D` pick the release asset that fits this machine:

1. Checksum, signature, certificate, SBOM, and attestation files are ignored, and a target's pattern selector keeps only matching names.
2. Only kinds gitnest can install on the target OS are considered (Linux: AppImage, `.tar`, `.tar.gz`, `.tgz`, `.zip`, `.whl`; Windows: `.zip`, `.exe`, `.msi`, `.whl`; macOS: `.tar`, `.tar.gz`, `.tgz`, `.zip`, `.whl`). `--ext EXT`, an extension selector, or a pattern ending in an extension restricts this to one kind.
3. `--asset-name SUBSTR` keeps assets whose name contains `SUBSTR`; `--asset-name ^SUBSTR` excludes them. The option is repeatable and case-insensitive.
4. Assets are matched on whole name tokens for the OS (`linux`, `windows`/`win`/`msvc`, `macos`/`darwin`/`apple`), the architecture (`x86_64`/`amd64`/`x64`, `arm64`/`aarch64`, `x86`/`i686`, `armv7`/`armhf`), and, on Linux, the libc (`gnu`, `musl`). Wheels are matched by their Python compatibility tags.
5. Fallbacks: Linux glibc accepts musl builds; macOS arm64 accepts universal, then x86_64 (Rosetta) builds; Windows arm64 accepts x64 builds; 64-bit x86 hosts accept 32-bit x86 builds only when no 64-bit build fits. Assets that name no OS are used only when no OS-specific asset fits.

The platform is detected from the machine, including Apple silicon under Rosetta and Windows ARM64 running x64 Python. Override it with `--os linux|windows|macos` and `--arch x86_64|arm64|x86|armv7` (aliases such as `darwin`, `amd64`, and `aarch64` are accepted).

Overrides are for downloading. `gitnest install` refuses a file whose name marks another OS, architecture, or libc than this machine, using the same rules and fallbacks as selection (so a musl build on glibc or a 32-bit x86 build on x86_64 is accepted, and names without platform tokens, such as source archives and pure-Python wheels, fit anywhere). With `-D` the check runs before downloading, and for updates before the old install is removed. Pass `--ignore-platform` to install such a file anyway, for example under Wine or emulation.

Configured preferences (see [Asset preferences](#asset-preferences)) then decide among valid choices: `preferred_extensions` for the target OS are tried in order as if each were `--ext`, so the architecture and libc ranking happens within the preferred kind, and `preferred_variants` break any remaining tie. `--ext` or a selector that sets the kind replaces the extension preferences; patterns and `--asset-name` filters still apply first.

If several assets still fit, gitnest asks you to choose on an interactive terminal and otherwise fails with the candidate list. If none fit, it lists every asset with the reason it was excluded, including formats gitnest cannot install yet such as `.tar.xz`, `.tar.zst`, `.deb`, or `.dmg`. When `--ext` or an extension selector is an archive format and the release has no asset of that kind, gitnest downloads the repository source archive instead (patterns never do). `--dry-run` prints the detected platform, every asset with its status, and the result without downloading; add `--yaml` for the same report as data.

#### Release channels

Without a tag, `gitnest download`, `gitnest install -D`, `gitnest install --update -D`, and `gitnest release latest` use the newest **stable** release. `--pre` includes pre-releases:

```sh
gitnest install -D --pre github/OWNER/REPO          # follow release candidates
gitnest release latest --pre gitlab/GROUP/APP
gitnest download github/OWNER/REPO/v2.0.0-rc1       # a tag always wins, pre-release or not
```

- On GitHub and GitHub Enterprise, pre-releases and drafts are what GitHub flags as such; `--pre` takes the newest non-draft release.
- On GitLab, which has no pre-release flag, a tag counts as a pre-release when a version number is followed by `alpha`, `beta`, `rc`, `pre`, `preview`, `dev`, `nightly`, `snapshot`, or `canary` (`v2.0.0-rc1`, `v1.0.0-beta.2`, `1.2.0.dev3`), or by PEP 440 short forms (`1.2.0rc1`, `1.2.0b2`, `1.0a1`); releases dated in the future count too. `--pre` takes the release GitLab reports as latest.
- `install -D` records the channel (`stable` or `prerelease`) with its selection inputs (see `gitnest list --installed --yaml`). `install --update -D` keeps it, so an app installed with `--pre` keeps following pre-releases; `--pre` on an update switches a stable record to `prerelease`. To return to stable, uninstall the app and install it again without `--pre`.
- `gitnest tag latest` is unaffected: tags have no channel.
- `--dry-run` shows the channel and the release it chose.

#### One-step install

`gitnest install -D TARGET` downloads into `APP_DIR/{provider}/{owner}/{repo}/{tag}/{filename}` and then installs that trusted file, with the same behavior and options as `gitnest install PATH`:

```sh
gitnest install -D github/OWNER/REPO                                   # latest release
gitnest install -D github/OWNER/REPO/v1.2.0                            # specific version
gitnest install -D --asset-name musl github/OWNER/REPO
gitnest install -D 'github/OWNER/REPO/*musl*.tar.gz'
gitnest install -D --pipx github/OWNER/REPO/.whl
gitnest install -D --dry-run github/OWNER/REPO
gitnest install -D https://github.com/OWNER/REPO/releases/tag/v1.2.0   # URLs work too
gitnest install --update -D github/OWNER/REPO                          # upgrade to latest
```

`-D` cannot be combined with `--untrusted` or `--from`, and `--tag` is accepted only with `--update` (to pick the installed version whose settings carry over): the version comes from the target. Selection options and `--dry-run` require `-D`. Passing a URL, or a release target that is not an existing local path, without `-D` fails with a hint. Commit URLs are rejected. "Latest" means the newest stable release, or with `--pre` the newest release including pre-releases (see [Release channels](#release-channels)); repositories without releases fail with a message suggesting a target with a tag, and repositories with only pre-releases suggest `--pre`.

An already downloaded file is reused when its size matches the release asset; a size mismatch fails and names the file. If the install fails after the download, the file is kept and the error shows the `gitnest install PATH` command to retry.

`--update -D` resolves the target release first and fails without downloading when that tag is already installed (when that version is installed but inactive, the error suggests `gitnest switch NAME TAG`). The new version is installed beside the old one and becomes active (see [Installed versions](#installed-versions)). It reuses the OS, architecture, libc, extension, `--asset-name` filters, and pattern recorded by the active version's `-D` install (or the version given with `--tag`/`--id`) unless you pass new selection options or a selector, which replace the recorded set. It also keeps the kind of the installed file (for example an AppImage stays an AppImage), even if your preferences changed since; pass `--ext`, an extension selector, or a pattern ending in an extension to switch kinds. A pattern that contains the version (`*1.2.0*`) will not match the next release, so prefer version-free patterns. If the new release no longer has that kind, the update fails before downloading. Install records created by `-D` store these selection inputs and the source URL or target; they appear in `gitnest list --installed --yaml`.

#### System packages (.deb and .rpm)

gitnest never installs or removes system packages and never runs `sudo`. Instead it downloads the package and prints one copy-paste command that pairs the package manager with a gitnest confirmation, so gitnest keeps tracking the app:

```sh
$ gitnest install -D github/OWNER/REPO/.deb
Downloaded app_1.2.0_amd64.deb to /home/me/.gitnest/github/OWNER/REPO/v1.2.0/app_1.2.0_amd64.deb
gitnest does not install system packages. Run:
  sudo apt install /home/me/.gitnest/github/OWNER/REPO/v1.2.0/app_1.2.0_amd64.deb && gitnest install --confirm /home/me/.gitnest/github/OWNER/REPO/v1.2.0/app_1.2.0_amd64.deb
```

- `.deb`/`.rpm` assets are chosen only when you ask for them, through `--ext`, a selector such as `github/OWNER/REPO/.deb` or `'github/OWNER/REPO/*.deb'`, or `assets.linux.preferred_extensions`. Preferences and `install -D` use them only when this machine's distribution supports them: Debian/Ubuntu family with `apt` for `.deb`, Fedora/RHEL family with `dnf` or SUSE family with `zypper` for `.rpm` (read from `ID`/`ID_LIKE` in `/etc/os-release`, with the package tools on `PATH`). `gitnest download github/OWNER/REPO/.deb` works anywhere, for example to fetch a package for another machine.
- `install -D` exits `0` after printing the command and writes no install record; its confirm part passes `--origin` with the download URL, so the confirmed record keeps it. A local `gitnest install ./app.deb` exits `1` with the same command; outside the downloaded layout the confirm part includes `--untrusted --from PROVIDER/OWNER/REPO/TAG` placeholders.
- `gitnest install --confirm PATH` reads the package name and version from the file (`dpkg-deb` or `rpm`), checks the system package database (`dpkg-query` or `rpm`), and only then records a `system_package` install. It fails if the package is missing or installed at another version. Confirming a newer version replaces the older record of the same package, and the package file is removed unless `--keep-source` is given.
- `gitnest uninstall NAME` for a system package prints `sudo apt remove PKG && gitnest uninstall --confirm PROVIDER/OWNER/REPO --id ID`, exits `0`, and keeps the record; `gitnest uninstall --confirm` checks the package is gone and then removes the record.
- `gitnest install --update -D TARGET` keeps the package kind, downloads the new package, and prints the install-and-confirm command; the old record stays until you confirm.
- With `--yaml`, `install -D` output has `download` and `handoff` (`package_manager`, `command`, `confirm_command`), each `removed` entry of `gitnest uninstall` output has `handoff` with the same keys plus `package_name`, and `gitnest list --installed --yaml` shows `package_name`, `package_version`, and `package_manager`. A program that runs the package manager itself installs `download.path` (or removes `handoff.package_name`) and then runs `handoff.confirm_command`; see [Handoff](#handoff).

> **Breaking changes:** `gitnest download --ext` is now optional and narrows platform selection, so releases with several assets of the same kind no longer fail when one fits this machine. Release asset URLs now download that exact file instead of any asset with the same extension.

By default, `gitnest install` only accepts paths inside that downloaded layout, `APP_DIR/{provider}/{owner}/{repo}/{tag}/{filename}`. Archives are extracted into the same `APP_DIR/{provider}/{owner}/{repo}/{tag}` directory as the downloaded asset, and AppImage files are marked executable in place.

Python wheel assets (`.whl`) can be downloaded like other release assets and installed only into an explicit virtual environment root with `gitnest install --venv PATH WHEEL.whl`. The virtual environment must contain `pyvenv.cfg`; gitnest runs that environment's Python with `-m pip install` (pip's output goes to stderr, so `--yaml` output stays parseable), records the venv, and deletes the wheel after a successful install unless `--keep-source` is used. Uninstall never removes packages from the venv, since it may have had them before; its note names the package and the exact `pip uninstall` command. Venv wheel installs cannot be updated: `--update` rejects them before downloading.

Use `gitnest install --pipx PATH` for Python application archives or wheels that expose command-line entry points. gitnest invokes `pipx` through the current Python environment, deletes the source after a successful install unless `--keep-source` is used, and passes `--suffix SUFFIX` to pipx when provided, so a second copy installs as `PACKAGESUFFIX` next to an existing one; updates keep the recorded suffix. With `--keep-source`, archive sources are also extracted into the repo/tag directory and pipx installs from that extracted directory.

Successful installs are recorded as YAML metadata in `APP_DIR/installs.yaml`, grouped by `provider/owner/repo` with multiple install records per repo. Records include the provider, the installed tag, absolute source and destination paths (relative `PATH` arguments are resolved, so uninstall works from any directory), extracted executables, created links and shortcuts, process details, notes, the pipx package name when applicable, and the [origin](#install-origin) when known. Failed process installs are not recorded. For pipx installs, gitnest records the app name pipx reports (package name plus suffix, as `pipx uninstall` needs it) and the suffix; it raises if the app name cannot be determined, or if pipx reports the app as already installed (pipx then changes nothing). Uninstall runs `pipx uninstall` first and stops with nothing removed if it fails, unless pipx no longer has the app.

Use `gitnest uninstall NAME` to remove an installed app and clean up recorded artifacts. `NAME` can be `provider/owner/repo`, or any trailing part of it made of whole segments (`owner/repo`, `subgroup/repo` for nested owners, or the repo name) when it identifies a single installed repository; otherwise gitnest lists the matching `provider/owner/repo` names. Without `--tag` or `--id`, every installed version of the app is removed; when that is more than one, gitnest lists them and asks on an interactive terminal, `-y/--yes` skips the question, and without a terminal and without `-y` the command fails with nothing removed. `--tag TAG` and `--id ID` remove one version (see [promotion](#installed-versions)). For each version, uninstall removes recorded links and shortcuts that still point into its directory (a launcher replaced by another tool is kept and reported in a note), runs `pipx uninstall` first when a pipx app name is recorded (a failure stops the uninstall there, and the error names the versions already removed), and removes the whole `APP_DIR/{provider}/{owner}/{repo}/{tag}` directory. Use `--keep-source` to keep destination files while still removing links/shortcuts and pipx installs. Windows installer-like records do not attempt system uninstall yet and report a manual uninstall note.

Use `gitnest install --update PATH` or `gitnest.update(PATH)` to update from an explicit new source. Trusted update sources must follow `APP_DIR/{provider}/{owner}/{repo}/{new-tag}/{filename}`; for local files outside `APP_DIR`, use `--untrusted --from PROVIDER/OWNER/REPO/NEW_TAG`. In update mode, `--tag` and `--id` select the installed version whose settings carry over (its kind and pipx suffix); by default the active version, else the most recently installed one. Archives, AppImages, and standalone `.exe` files update as described in [Installed versions](#installed-versions). Updates fail before changing anything if the target tag is already installed, or if a launcher name is now taken by a file that is not a launcher of this app. pipx updates uninstall the old version before installing the new source and reuse the old pipx suffix. `--keep-source` keeps the new source and the directories of versions that retention removes. Wheels without pipx, app bundles, and installer-like Windows records cannot be updated.

Use `gitnest list` or `gitnest.list_apps()` to inspect downloaded and installed apps under `APP_DIR`. The default view scans `APP_DIR/{provider}/{owner}/{repo}/{tag}` for known providers (other directories in `APP_DIR`, such as software gitnest did not download, are ignored) and overlays install metadata; each tag directory is one downloaded item with top-level content counts, and each installed metadata record is shown as a separate starred row; `active` marks the version whose launchers are in use, and a warning names the `gitnest switch` command that completes an interrupted switch. Use `gitnest list --installed` to show metadata-installed records only, including records whose destination is missing. Human output uses Rich panels grouped by provider, owner, and repo; add `--yaml` for the same grouped structure as data (a `providers` list, each with `name` and `owners`).

Use `gitnest install --untrusted --from PROVIDER/OWNER/REPO/TAG PATH` to install a local file outside the downloaded layout. `--from` is a release target with a tag and no selector; it determines the destination `APP_DIR/{provider}/{owner}/{repo}/{tag}`, and slash-containing tags replace `/` with `-` only for the directory name. Nested owners are stored in one directory with `~` between their groups, so `--from direct/acme/tools/cli/-/1.0` installs into `APP_DIR/direct/acme~tools/cli/1.0`; records, `gitnest list`, and messages show the owner as `acme/tools`, and `gitnest install APP_DIR/direct/acme~tools/cli/1.0/FILE` reads it back. Owners cannot contain `~`.

#### Cleaning downloads

`gitnest download`, failed installs, and installs of other kinds leave release files in `APP_DIR` that no installed version uses. `gitnest clean` deletes them:

```sh
gitnest clean --dry-run                          # list unused downloads and their sizes
gitnest clean fd -y                              # delete fd's unused downloads without asking
gitnest clean github/sharkdp/fd --tag v10.2.0    # one tag directory
```

- An unused download is a tag directory `APP_DIR/{provider}/{owner}/{repo}/{tag}` of a known provider that no install record uses, or a partial download (`*.part`) anywhere in that layout. Installed versions, active or inactive, are never deleted, nor is anything inside them except partial downloads; remove them with `gitnest uninstall`. Directories outside the provider layout are ignored, as in `gitnest list`.
- Without `NAME`, every provider is cleaned. `NAME` follows the `gitnest uninstall` naming rules but also matches apps that were only downloaded; `--tag TAG` needs `NAME`.
- gitnest lists the paths with their sizes and the total and asks on an interactive terminal; `-y/--yes` skips the question. Without a terminal and without `-y`, nothing is deleted and the command fails (exit `1`). `--dry-run` lists the paths on stdout without asking. Repository, owner, and provider directories left empty are removed.
- Do not run `gitnest clean` while a download is in progress in another terminal: its partial file would be deleted and that download fails (run it again).

#### Installed versions

gitnest keeps several installed versions of an app side by side. The **active** version is the one that owns the app's launchers and user-menu shortcuts; a version without launchers is inactive, and gitnest never calls it active, since it cannot tell whether you use it. `gitnest list --installed` marks active versions.

```sh
gitnest install --update -D github/sharkdp/fd   # v10.2.0 becomes active; v9.0.0 stays, inactive
gitnest switch fd v9.0.0                        # roll back: the launchers run v9.0.0 again
gitnest uninstall fd --tag v10.2.0              # remove one version
gitnest uninstall fd -y                         # remove every version
```

- **Updates keep the previous version.** For archives, AppImages, and standalone `.exe` files, `gitnest install --update` installs the new version beside the installed ones, moves the active version's launchers to it, and then applies `KEEP_VERSIONS`. The old version is untouched until the new one is installed and active: if the switch fails, the new version's files and record are removed and the old version stays active. `--no-links` installs the new version inactive. pipx updates still replace the old version.
- **`gitnest switch NAME TAG`** moves the launchers and shortcuts of the active version to the installed version `TAG`, keeping their names. Each launcher runs the same executable inside `TAG`: the same relative path for archives, and `TAG`'s own file for AppImages and standalone `.exe` files, whatever its versioned name. Every check runs first: a missing executable, a launcher name held by a file that is not a launcher of this app, or a kind that cannot switch (pipx, venv wheels, system packages, Windows installers, app bundles) fails with nothing changed. `-l NAME:PATH` gives `TAG` exactly those launchers. With no active version, gitnest asks which executables get launchers on an interactive terminal; otherwise pass `-l`. Switching to the active version changes nothing.
- **Side-by-side installs.** Installing another version of an app that has an active version, without `--update`, installs it inactive: no launchers, no launcher questions, and a note suggesting `gitnest switch`. Explicit `-l` options still create launchers.
- **Retention.** `KEEP_VERSIONS` (default `3`, `null` for no limit) bounds how many versions of an app stay installed. After an install or update adds a version, gitnest uninstalls the oldest inactive versions by install time; it never removes the active version, and versions of kinds that cannot switch neither count nor get removed. A version it cannot remove stays installed with a note.
- **Promotion.** `gitnest uninstall NAME --tag TAG` of the active version moves the launchers to the most recently installed remaining version and reports that it is now active. When another version stays active (with launchers of other names), nothing is promoted. When that is impossible (for example its executable is missing), the uninstall still succeeds, no version is active, and the output says why and suggests `gitnest switch`.
- **Interrupted switches.** A switch rewrites the launchers first and saves the records last. If it is interrupted in between, `gitnest list` warns that the launchers run another version than recorded and names the `gitnest switch` command that completes it; gitnest never repairs it on its own.

#### Apps without a forge

Apps published outside a supported forge (SourceForge, a vendor website, a file-sharing link) use the built-in `direct` provider. Download the file yourself, then install it with `OWNER` as the publisher and `REPO` as the app name:

```sh
gitnest install --untrusted --from direct/acme/tool/1.2 \
  --origin https://sourceforge.net/projects/tool/files/tool-1.2.AppImage ./tool-1.2.AppImage
gitnest install --update --untrusted --from direct/acme/tool/1.3 ./tool-1.3.AppImage
gitnest uninstall tool -y
```

`direct` apps live in `APP_DIR/direct/{owner}/{repo}/{tag}` and update, uninstall, and list like any other provider. gitnest cannot download them: `gitnest download direct/...` and `gitnest install -D direct/...` fail and show the install command to use. A configuration entry named `direct` never defines a custom provider.

#### Install origin

Every install record has an optional `origin` saying where the file came from. Pass `--origin TEXT` (a URL, or a short description such as `sourceforge` or `USB stick from vendor`) to any local install, including `--untrusted`, `--update`, and `--confirm`. `install -D` records the downloaded asset or source archive URL itself and rejects `--origin`; for `.deb`/`.rpm` handoffs, the printed `--confirm` command carries that URL as `--origin`. Updates record only the origin of the new version; the old one is never carried over. `gitnest list --installed` shows `from=HOST` for URL origins and the text otherwise; `--yaml` shows the full value. The origin is informational: gitnest never fetches it. Records written before this field existed show no origin.

Link creation creates command launchers (symlinks, or `NAME.cmd` wrappers on Windows) in the launcher directory and user-menu shortcuts for the current platform. The launcher directory is `BIN_DIR` from the configuration when set, else `$XDG_BIN_HOME`, else `~/.local/bin` (`%USERPROFILE%\.local\bin` on Windows), the same directory pipx and uv use. Use repeatable `--link NAME:PATH` to create exact links and skip auto-detection. If no link option is provided and stdin is a TTY, gitnest lists the detected executables, asks which ones get launchers, and then asks each launcher name, proposing the repository name (or `REPO-STEM` when several are selected); Enter accepts the proposal, and an invalid, repeated, or taken name is asked again. Each launcher gets a user-menu shortcut of the same name, and the install output lists both. Non-interactive installs create no links; use `--no-links` to skip link creation entirely. Updates move the active version's launchers to the new version without asking.

Because the launcher directory is shared, gitnest never overwrites a file there. All launcher and shortcut names are checked before any is created; if one is taken (including by a broken link), the install fails naming the file, creates no launchers, keeps the source, and removes the files it extracted, so you can retry with another `--link NAME:PATH` or `--no-links`.

Use `gitnest ensurepath` or `gitnest.ensure_path()` to ensure the launcher directory is available on `PATH` (many Linux distributions already include `~/.local/bin`; macOS and Windows do not). On Linux and macOS, gitnest detects the current shell and appends to the matching user shell file. On Windows, gitnest updates the current user's PATH registry entry and falls back to the PowerShell profile if registry updates are unavailable.

### Installation safety

`gitnest install` accepts local paths; with `-D` it downloads a release target or URL into `APP_DIR` first.
Check what `-D` would pick with `--dry-run`, especially on Windows, where installer-like assets execute.
`--untrusted` permits sources outside the downloaded layout; it is not a sandbox.
Only install assets you trust: Windows installer-like assets execute programs.
gitnest never runs `sudo`; `.deb`/`.rpm` installs happen only when you run the printed package manager command,
and package installation scripts then run as root.
Updates of archives, AppImages, and standalone `.exe` files keep the old version until the new one is active,
so `gitnest switch` rolls back; pipx updates uninstall the old version first and have no rollback.
Uninstall normally removes the entire recorded repo/tag directory; `--keep-source`
preserves destination files but still removes launchers, metadata, and pipx apps.

## Configuration

Configuration is managed by Confease in the platform's standard locations:

- **User file** (editable): `conf.yaml` in the per-user config directory, e.g.
  `~/.config/gitnest/conf.yaml` on Linux and macOS (or `$XDG_CONFIG_HOME/gitnest/conf.yaml`);
  Windows uses its native per-user config directory.
- **System files** (read-only): `gitnest/conf.yaml` in each `$XDG_CONFIG_DIRS` entry
  (default `/etc/xdg/gitnest/conf.yaml`), useful for machine-wide settings.

Precedence is user file > system files > built-in defaults.
`gitnest config --yaml` prints the resolved user path. `token` may be null;
unauthenticated requests are still attempted when possible. Set a token to raise
rate limits and to reach private repositories.

Use `gitnest config` to open the user file in Confease's embedded terminal editor,
including malformed files that need repair. An interactive terminal is required.
Press **F2/F3** to validate and save or **Ctrl-Q** to cancel without changing the file.
When the file is missing, the editor opens with the built-in defaults as comments;
uncomment a setting (and its parent section) to override it. The file is created
only on acceptance. Defaults are not copied into an existing file.
The command reports the configuration path on return; `--yaml` returns only
`path`, not configuration values or an assertion that changes were saved.

```yaml
APP_DIR: ~/.gitnest
BIN_DIR: null      # launcher directory; null means $XDG_BIN_HOME, else ~/.local/bin
KEEP_VERSIONS: 3   # installed versions kept per app; null keeps every version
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
`gitnest download https://gitlab.gnome.org/GNOME/gtk` suggests
`gnome: {url: https://gitlab.gnome.org, provider: gitlab}`.

### Tokens

Each provider instance has its own token: `github.token` for github.com,
`gitlab.token` for gitlab.com, `gitea.token` for gitea.com, and `NAME.token` for a
custom provider `NAME`. gitnest sends a token only to its own instance's web and API
hosts (for github.com, `github.com` and `api.github.com`; for gitlab.com, `gitlab.com`), never to other hosts or to
the download hosts that release files redirect to.

Release assets and source archives download through the provider API, so with a
token that grants access, private repositories download like public ones. Downloaded
file names and install records still use the browser URLs (`.../releases/download/...`,
`.../archive/refs/tags/TAG.zip`). Each download costs one API request, which counts
against the rate limit (60 requests per hour without a token on github.com).

## Documentation

## License
