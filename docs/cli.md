# CLI usage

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
[release target](downloads.md#release-targets) such as `github/OWNER/REPO/v1.0.0` or a URL.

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

gitnest download [SELECTION] [DIGEST] TARGET
gitnest install -D|--download [SELECTION] [DIGEST] [-k|--keep-source] [-l|--link NAME[:PATH] ... | --no-links] TARGET
gitnest install --update -D|--download [SELECTION] [--tag TAG] [--id ID] TARGET
gitnest install [DIGEST] [-k|--keep-source] [-l|--link NAME[:PATH] ... | --no-links] PATH
gitnest install -u|--untrusted --from PROVIDER/OWNER/REPO/TAG [--origin TEXT] \
  [-l|--link NAME[:PATH] ... | --no-links] PATH
gitnest install --venv PATH PATH_TO_WHEEL.whl
gitnest install --pipx [--suffix SUFFIX] PATH
gitnest install --update [-k|--keep-source] [--tag TAG] [--id ID] PATH
gitnest install --update --untrusted --from PROVIDER/OWNER/REPO/NEW_TAG \
  [--origin TEXT] [--tag TAG] [--id ID] PATH
gitnest install --confirm [DIGEST] [-k|--keep-source] [--untrusted --from PROVIDER/OWNER/REPO/TAG] PACKAGE.deb|PACKAGE.rpm
gitnest install --confirm [--program NAME] [-k|--keep-source] [--untrusted --from PROVIDER/OWNER/REPO/TAG] \
  INSTALLER.msi|INSTALLER-setup.exe       (Windows only)
gitnest uninstall [-k|--keep-source] [-y|--yes] [--tag TAG] [--id ID] [--confirm] NAME
gitnest switch [--id ID] [-l|--link NAME[:PATH] ...] NAME TAG
gitnest list [-i|--installed]
gitnest clean [--dry-run] [-y|--yes] [NAME [--tag TAG]]

gitnest ensurepath
gitnest config
gitnest [--yaml] --version
gitnest                     (interactive interface; terminal only)

SELECTION: [--ext EXT] [--os OS] [--arch ARCH] [--asset-name SUBSTR ...] [--dry-run]
DIGEST: [--sha256 HEX] [--require-digest]      (every install form, including --update and --confirm)
```

`--sha256 HEX` is the SHA-256 digest the file must have: 64 hexadecimal characters in any
case, optionally prefixed with `sha256:`. Another value is a usage error (exit status 2)
before any request. It replaces the forge digest and checksum files, and it is the only
digest of a local file. `--require-digest` refuses a file without an expected digest
instead of installing it unverified; the `REQUIRE_DIGEST` setting makes it the default. It
works without `-D`. See [Verifying downloads](installing.md#verifying-downloads).

Use `--yaml` for structured output. For nested `tag` and `release` commands,
place it before the action, not after it:

```sh
gitnest tag --yaml latest github/astral-sh/uv
gitnest release --yaml get github/astral-sh/uv/0.5.0
gitnest list --installed --yaml
```

`tag` and `release` take one `TARGET`, a [release target](downloads.md#release-targets) or a
URL, never a selector. `get` needs a tag (`github/OWNER/REPO/TAG`, or a URL such as
`/releases/tag/TAG` or `/tree/TAG`) and matches it exactly (`v1.2.0` is not
`1.2.0`); `list` and `latest` take the repository only. `track` takes commit
URLs, or commit IDs with `--repo PROVIDER/OWNER/REPO`.

`-l/--link NAME:PATH` names a launcher and the executable it runs (`PATH` inside
the installed version). `-l NAME` alone lets gitnest pick the executable: the
one named `NAME`, ignoring case, `.AppImage`, and Windows suffixes such as
`.exe`, else the only one detected. So `gitnest install -D github/BurntSushi/ripgrep -l rg`
links `rg` on Linux and macOS and `rg.exe` on Windows. When neither rule picks
exactly one, the install fails listing the executables; pass `NAME:PATH` then.
`switch -l` accepts both forms. See [Launchers and PATH](installing.md#launchers-and-path).

gitnest never runs Windows installers (`.msi`, or `.exe` named `setup`, `installer`, or
`install`): `install -D` selects them only on request (for example
`'github/OWNER/REPO/*Setup*.exe'` or `--ext .msi`) and prints a PowerShell command that
runs the installer and then `gitnest install --confirm`. `--program NAME`, only with
`--confirm` for an installer, records the install only when Windows lists a program
whose name contains `NAME`. See [Windows installers](installing.md#windows-installers).

`--yaml` also works before the top-level command (`gitnest --yaml list`). The
documented fields of every YAML document, their stability rule, and the exit
statuses are in [YAML output](yaml-output.md).
`track --output PATH` writes CSV **and** prints results; an existing CSV is overwritten.

## Output, progress, and verbosity

stdout carries data only: `track`, `tag`, `release`, and `list` results, the
`--dry-run` report, and every `--yaml` document. Everything else goes to stderr:
status messages (selected asset, download, install result, created launchers
and shortcuts, notes), warnings such as the `.deb`/`.rpm` or Windows installer
handoff command,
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
