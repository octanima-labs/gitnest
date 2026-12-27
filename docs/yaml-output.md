# YAML output

`--yaml` turns gitnest into a CLI API for other programs. This reference describes
**YAML schema 2**. Check it once per session with `gitnest --yaml --version`:

```sh
$ gitnest --yaml --version
version: 0.5.0
yaml_schema: 2
```

`gitnest --version` alone prints `gitnest 0.5.0`.

Schema 2 (gitnest 0.4.0) changed the [Update result](#update-result) and the
[Uninstall result](#uninstall-result) for [installed versions](installing.md#installed-versions):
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
| `0` | Success, including a `.deb`/`.rpm` or Windows installer handoff that records nothing | Exactly one YAML document |
| `1` | Command failure | Empty; the error goes to stderr |
| `2` | Usage error | Empty; the usage text goes to stderr |
| `130` | Interrupted (Ctrl-C) | Empty |

A handoff is recognized by the `handoff` key in the `install -D` and `uninstall`
documents, not by the exit status; its `kind` is `system_package` or
`windows_installer`. To run the step with your own tooling, install
`download.path` (or remove `handoff.package_name`) with `handoff.package_manager`,
or run the Windows installer `download.path` with your own arguments, then run
`handoff.confirm_command`.

An install that records nothing and is not a handoff is a failure: a pip or pipx
run that exits with an error exits `1` with no YAML document, and stderr names
the command and its exit code.

**Notation.** `a.b` is key `b` inside mapping `a`; `a[].b` is key `b` in each
item of list `a`; the items of a list document are `[]`. Documented keys are
always present unless the table says otherwise, and their value may be `null`
where the type says so. Paths are absolute path strings; dates are ISO 8601
strings as the provider reports them.

## Version

`gitnest --yaml --version` (or `gitnest --version --yaml`): a mapping.

| Key | Type | Description |
|---|---|---|
| `version` | string | The gitnest version, such as `'0.5.0'` |
| `yaml_schema` | integer | The schema number of every `--yaml` document |

## Commits

`gitnest track --yaml ...`: a list with one item per commit.

| Key | Type | Description |
|---|---|---|
| `[].sha` | string | Full commit ID |
| `[].message` | string | Commit message |
| `[].date` | string | Commit date |

## Tags

`gitnest tag --yaml list|latest|get TARGET`: a list with one item per tag (one for `latest` and `get`).

| Key | Type | Description |
|---|---|---|
| `[].name` | string | Tag name |
| `[].sha` | string | Commit ID the tag points to |
| `[].url` | string | URL of the tagged commit (API URL on GitHub, web page on GitLab) |

## Releases

`gitnest release --yaml list|latest|get TARGET`: a list (one item for `latest` and
`get`) whose items are [Release](#release) mappings, so `[].tag_name` is each
release's tag.

## Release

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

## Asset

A release file.

| Key | Type | Description |
|---|---|---|
| `name` | string | File name, used for selection and saving |
| `size` | integer or null | Size in bytes; `null` on GitLab |
| `download_url` | string | Browser download URL |
| `content_type` | string or null | MIME type reported by the provider |
| `label` | string or null | Provider display label when it differs from `name` |
| `digest` | string or null | Lower-case SHA-256 hex digest the forge publishes for the file (GitHub, assets uploaded since June 2025); `null` otherwise |

## Verification

The SHA-256 outcome of a downloaded or installed file (see
[Verifying downloads](installing.md#verifying-downloads)): a mapping.

| Key | Type | Description |
|---|---|---|
| `status` | string | `verified` (the file matched an expected digest), `unverified` (no expected digest existed), or `unknown` (records written before gitnest verified files, and `.app` directories) |
| `source` | string or null | Where the expected digest came from: `user` (`--sha256`), `forge`, or `checksum-file`; `null` unless `verified` |
| `checksum_file` | string or null | Name of the checksum file for `checksum-file`; `null` otherwise |
| `sha256` | string or null | The file's computed SHA-256 digest; `null` when `unknown` |

## Selection inputs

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

## Download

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
| `verification` | mapping | The file's [Verification](#verification): `verified` or `unverified` |

## Dry-run report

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
| `digest` | mapping or null | The digest the selected file would be verified against; `null` when no single file is selected (`ambiguous`, `no_match`). Checksum files are read into memory for it; the file itself is not downloaded |
| `digest.source` | string or null | `user`, `forge`, or `checksum-file`; `null` when the file would be unverified |
| `digest.checksum_file` | string or null | Checksum file name for `checksum-file` |
| `digest.expected` | string or null | Expected SHA-256 digest |
| `digest.required` | boolean | Whether verification is required (`--require-digest` or `REQUIRE_DIGEST`) |
| `digest.blocked` | boolean | `true` when verification is required and no digest exists, so the download or install would fail |

## Download and install

`gitnest install --yaml -D TARGET` (also with `--update`): a mapping with `download`
and exactly one of `install`, `update`, or `handoff`.

| Key | Type | Description |
|---|---|---|
| `download` | mapping | Always present |
| `download.path` | path | The downloaded file; for a handoff, the package or installer to run |
| `download.filename` | string | File name |
| `download.tag` | string | Release tag |
| `download.source` | string | `asset` or `archive` |
| `download.source_url` | string | Browser URL of the file, recorded as the install origin |
| `download.size` | integer | Size in bytes |
| `download.reused` | boolean | `true` when an existing file was kept |
| `download.selection` | mapping or null | [Selection inputs](#selection-inputs) |
| `download.verification` | mapping | The downloaded file's [Verification](#verification); the install records the same outcome |
| `install` | mapping | Present for a new install: the [Install result](#install-result) |
| `update` | mapping | Present for an update: the [Update result](#update-result) |
| `handoff` | mapping | Present when a `.deb`/`.rpm` or a Windows installer was selected: the [Handoff](#handoff); nothing is recorded |

## Install result

`gitnest install --yaml PATH` and `gitnest install --yaml --confirm PATH`: a mapping.

| Key | Type | Description |
|---|---|---|
| `source_path` | path | The installed file |
| `destination` | path | The `APP_DIR/PROVIDER/OWNER/REPO/TAG` directory |
| `extracted_paths` | list of paths | Top-level extracted files and directories |
| `kind` | string | `archive`, `appimage`, `executable` (a bare executable), `windows_executable`, `windows_installer`, `app_bundle`, `python_wheel`, `pipx`, or `system_package` |
| `executable_paths` | list of paths | Executables that got launchers |
| `link_paths` | list of paths | Launchers created in the launcher directory |
| `shortcut_paths` | list of paths | User-menu shortcuts |
| `notes` | list of strings | Result notes |
| `keep_source` | boolean | Whether `--keep-source` was given |
| `source_removed` | boolean | `true` when the source file was deleted |
| `exit_code` | integer or null | Exit status of the pip or pipx process |
| `success_verified` | boolean | `true` when `--confirm --program` verified a Windows installer |
| `verified` | boolean or null | For a `windows_installer`: `true` when `--program` matched an installed program, `false` when recorded on acknowledgment; `null` for other kinds |
| `programs` | list | For a verified `windows_installer`: the matched installed programs, each with `name` and `version` (string or null); empty otherwise |
| `pipx_name` | string or null | pipx app name (package name plus suffix) |
| `pipx_suffix` | string or null | pipx `--suffix` |
| `package_name` | string or null | System package name (`system_package` only) |
| `package_version` | string or null | System package version |
| `package_manager` | string or null | `apt`, `dnf`, or `zypper` |
| `venv` | path or null | Virtual environment of a `python_wheel` install |
| `icon_path` | path or null | Icon of the Linux user-menu shortcuts this install created; `null` without one (see [Shortcut icons](installing.md#shortcut-icons)) |
| `icon_source` | string or null | `appimage`, `archive`, or `option` (`--icon`); `null` without an icon |
| `verification` | mapping or null | The installed file's [Verification](#verification), as recorded; `unknown` for `.app` directories |

## Update result

`gitnest install --yaml --update PATH`, and `update` in [Download and install](#download-and-install): a mapping.

| Key | Type | Description |
|---|---|---|
| `provider` | string | Provider name |
| `owner` | string | Owner; nested groups joined with `/` |
| `repo` | string | Repository |
| `new_tag` | string | Installed tag |
| `install` | mapping | The new version's [Install result](#install-result); its launchers and shortcut icon come through `switch` |
| `switch` | mapping or null | The [Switch result](#switch-result) that made the new version active; `null` when nothing switched (`--no-links`, no active version, or a pipx update) |
| `removed` | list | Versions the update removed, each a [Removed version](#removed-version): the oldest beyond `KEEP_VERSIONS`, or the replaced pipx version |
| `notes` | list of strings | Update notes |

## Switch result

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
| `icon_path` | path or null | Icon the active version's Linux shortcuts show; `null` without one |
| `icon_source` | string or null | `appimage`, `archive`, or `option`; `null` without an icon |

## Uninstall result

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

## Removed version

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

## Handoff

A system package or Windows installer step left to the user or the calling program.

| Key | Type | Description |
|---|---|---|
| `kind` | string | `system_package` (`.deb`/`.rpm`) or `windows_installer` |
| `package_manager` | string or null | `apt`, `dnf`, or `zypper`; `null` for a Windows installer |
| `package_name` | string or null | Package to remove; set in uninstall handoffs, `null` in install handoffs |
| `command` | string | A system package: the package manager step joined with `&&` to `confirm_command` (POSIX shell). A Windows installer: `installer_command` joined with `;` to `confirm_command` (PowerShell) |
| `installer_command` | string or null | For a Windows installer, `Start-Process -Wait` on the installer (`msiexec /i` for `.msi`); `null` for system packages |
| `confirm_command` | string | The `gitnest install --confirm` or `gitnest uninstall --confirm` command alone |

## App list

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

## List item

A downloaded tag directory, or an installed record.

| Key | Type | Description |
|---|---|---|
| `name` | string | Tag directory name or installed tag |
| `kind` | string | Install kind for records; for downloads the content kind (`archive`, `appimage`, `executable` for a bare ELF or Mach-O program, `windows_executable`, `windows_installer`, `app_bundle`, `python_wheel`, or `file`), `mixed`, or `directory` |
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
| `verified` | boolean or null | For a `windows_installer` record: `true` when `--program` verified it, `false` when recorded on acknowledgment; `null` for other kinds and for records of gitnest 0.6.0 and earlier |
| `programs` | list | For a verified `windows_installer` record: the matched installed programs, each with `name` and `version`; empty otherwise |
| `verification` | mapping or null | For an installed record: its [Verification](#verification) (`unknown` for records written before gitnest verified files); `null` for downloads |

## Clean result

`gitnest clean --yaml` (also with `--dry-run`): a mapping.

| Key | Type | Description |
|---|---|---|
| `dry_run` | boolean | `true` with `--dry-run`: nothing was deleted |
| `paths` | list | Deleted paths, or with `--dry-run` the paths that would be deleted |
| `paths[].path` | path | An unused tag directory or a partial download (`*.part`) |
| `paths[].size` | integer | Bytes of the regular files it holds |
| `freed` | integer | Total bytes deleted; `0` with `--dry-run` |

## PATH setup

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

## Config path

`gitnest config --yaml`: a mapping.

| Key | Type | Description |
|---|---|---|
| `path` | path or null | The user configuration file |
| `system_paths` | list of paths | Existing read-only system configuration files, most important first; their values apply below the user file |
