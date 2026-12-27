# Installing and managing apps

`gitnest install` installs a release file and records it in `APP_DIR/installs.yaml`, so
gitnest can later switch, update, or uninstall it. With `-D` it downloads the file
first. Archives are extracted, AppImages marked executable, and executables get
launchers on your `PATH`; Python apps go through pipx or into a virtual environment.
`.deb`/`.rpm` packages are handed to your package manager and Windows installers to
you: gitnest downloads them and records them once you confirm.

## One-step install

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

`-D` cannot be combined with `--untrusted` or `--from`, and `--tag` is accepted only with `--update` (to pick the installed version whose settings carry over): the version comes from the target. Selection options and `--dry-run` require `-D`. Passing a URL, or a release target that is not an existing local path, without `-D` fails with a hint. Commit URLs are rejected. "Latest" means the newest stable release, or with `--pre` the newest release including pre-releases (see [Release channels](downloads.md#release-channels)); repositories without releases fail with a message suggesting a target with a tag, and repositories with only pre-releases suggest `--pre`.

An already downloaded file is reused when its size matches the release asset and it passes [verification](#verifying-downloads) again; a size mismatch fails and names the file. If the install fails after the download, the file is kept and the error shows the `gitnest install PATH` command to retry (repeating `--pipx`, `--suffix`, and `--venv`, and `--sha256` with the verified digest when the download was verified).

An install that records nothing fails: when pip or pipx exits with an error (or cannot start), gitnest exits `1`, prints no `--yaml` document, names the command and its exit code, keeps the source, and writes no record. A failed pipx update also says that the previous version was already removed. Handoffs of system packages and Windows installers are not failures: they exit `0`.

`--update -D` resolves the target release first and fails without downloading when that tag is already installed (when that version is installed but inactive, the error suggests `gitnest switch NAME TAG`). The new version is installed beside the old one and becomes active (see [Installed versions](#installed-versions)). It reuses the OS, architecture, libc, extension, `--asset-name` filters, and pattern recorded by the active version's `-D` install (or the version given with `--tag`/`--id`) unless you pass new selection options or a selector, which replace the recorded set. It also keeps the kind of the installed file (for example an AppImage stays an AppImage), even if your preferences changed since; pass `--ext`, an extension selector, or a pattern ending in an extension to switch kinds. A pattern that contains the version (`*1.2.0*`) will not match the next release, so prefer version-free patterns. If the new release no longer has that kind, the update fails before downloading. Install records created by `-D` store these selection inputs and the source URL or target; they appear in `gitnest list --installed --yaml`.

## Verifying downloads

gitnest checks that every file it saves or installs is byte for byte the file the
publisher released. It computes the file's SHA-256 digest and compares it with the
first expected digest available, in this order:

1. **`--sha256 HEX`** (`user`): a digest you trust, 64 hexadecimal characters in any
   case, optionally prefixed with `sha256:`. It replaces every other source; when the
   forge publishes another digest, gitnest warns and still uses yours.
2. **The forge digest** (`forge`): GitHub publishes a SHA-256 digest for every release
   asset uploaded since June 2025. GitLab release links have none.
3. **Checksum files of the release** (`checksum-file`): first the per-asset files
   `ASSET.sha256` and `ASSET.sha256sum`, then release-wide files whose name contains
   `sha256sums` or `checksums` in any case (`SHA256SUMS`, `sha256sums.txt`,
   `checksums.txt`, goreleaser's `tool_1.0_checksums.txt`, HashiCorp's
   `terraform_1.9.0_SHA256SUMS`). Signatures and certificates (`.sig`, `.asc`,
   `.minisig`, `.pem`, `.crt`, `.cert`, `.sigstore`, `.sigstore.json`) are never read
   as checksum files. gitnest reads GNU lines (`HASH  NAME`, `HASH *NAME`), BSD lines
   (`SHA256 (NAME) = HASH`), and per-asset files that hold only the hash; names match
   exactly after a leading `*` or `./`, and SHA-512 or MD5 lines are ignored.

Without any of them the file is **unverified**: gitnest installs it, warns, and records
that. `--require-digest`, or `REQUIRE_DIGEST: true` in the
[configuration](configuration.md), refuses such a file before anything is downloaded
or installed. Source archives (`/archive/refs/tags/TAG.zip`, `.tar.gz` fallbacks) have
no published digest: only `--sha256` verifies them.

```sh
gitnest install -D github/OWNER/REPO                          # forge digest or checksum file
gitnest install -D --require-digest github/OWNER/REPO         # refuse unverifiable files
gitnest download --sha256 HEX github/OWNER/REPO/v1.0.0/.zip   # a source archive you checked
gitnest install --untrusted --from direct/PUBLISHER/APP/1.0 --sha256 HEX ./app.AppImage
```

- **Checksum files are read, not saved.** gitnest fetches them into memory with the same
  credentials as assets, at most 1 MiB each and 8 per file it verifies. A conflict fails
  before the download: two per-asset files, or release-wide files, that list different
  hashes for the file (including one file listing it twice). A per-asset file that lists
  the file wins over release-wide files, which are then not read. A checksum file that
  cannot be read (an HTTP error, a timeout, more than 1 MiB, not UTF-8 text), or more
  than 8 applicable files, also fails, even without `--require-digest`: gitnest does not
  silently install unverified when a release publishes checksums. A file that lists other
  names only lets gitnest try the next group. Pass `--sha256` to go ahead.
- **What checksum files protect against.** They come from the same release as the file,
  so they catch corruption and tampering on mirrors and download hosts, not a compromised
  release. The forge digest is computed by the forge at upload. Signatures and
  attestations (Sigstore, GPG, SLSA) are not checked.
- **Mismatches install nothing.** A new download is written to a temporary file of its
  own (`FILENAME.RANDOM.part`), hashed while it downloads, and given its final name only
  when it matches, with a hard link that never replaces an existing file. If another
  download saved the same file first, this one fails and keeps that file; rerun to verify
  and reuse it. `APP_DIR` must be on a file system with hard links (not FAT or exFAT).
  A reused download is hashed again: on a mismatch it is removed when no installed
  version uses its directory, so a rerun downloads it again, and kept otherwise (for
  example an installed AppImage, whose launchers keep working); the error says which. A
  mismatch of `install -D` suggests the same `gitnest install -D TARGET` command with
  your options.
- **Local files** (`gitnest install PATH`, `--update PATH`, `--confirm PATH`) are verified
  only with `--sha256`, without network access, before anything changes. A mismatch
  fails and keeps your file. Without `--sha256` they are recorded unverified, or refused
  when verification is required. `.app` directories are not files: they are recorded with
  an unknown verification, and `--sha256` or required verification refuses them.
- **Handoffs** of `.deb`/`.rpm` packages and Windows installers are verified before the
  command is printed, and its `gitnest install --confirm` part carries `--sha256` with the
  verified digest, so confirming hashes the file again and records it as verified by
  `user`.
- **Records.** Every install record keeps the file's digest (`sha256`), the source of the
  expected digest (`digest_source`), and the checksum file name (`checksum_file`).
  `gitnest list --installed` shows `digest=verified(SOURCE)`, `digest=unverified`, or
  `digest=unknown` (records of earlier gitnest versions); the interactive interface shows
  it in the version details, and `--yaml` reports a
  [Verification](yaml-output.md#verification) mapping. Updates record the new file's own
  verification; they never reuse an old digest or `--sha256`.
- **Dry runs** (`--dry-run`) and checks in the interactive interface read the checksum
  files they need into memory and report the digest that would be used, or that the file
  would be unverified or refused; they never fetch the file itself and write nothing.

## System packages (.deb and .rpm)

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
- With `--yaml`, `install -D` output has `download` and `handoff` (`package_manager`, `command`, `confirm_command`), each `removed` entry of `gitnest uninstall` output has `handoff` with the same keys plus `package_name`, and `gitnest list --installed --yaml` shows `package_name`, `package_version`, and `package_manager`. A program that runs the package manager itself installs `download.path` (or removes `handoff.package_name`) and then runs `handoff.confirm_command`; see [Handoff](yaml-output.md#handoff).

## Windows installers

gitnest never runs Windows installers: they may need administrator rights or a person at the wizard, and a wizard with nobody to click it hangs. An installer is an `.msi` file, or an `.exe` whose name (without `.exe`) contains `setup`, `installer`, or `install`, ignoring case; other `.exe` files are standalone executables, which gitnest installs as before. gitnest decides this from the file name only, on every OS.

```powershell
PS> gitnest install -D 'github/laurent22/joplin/*Setup*.exe'
Downloaded Joplin-Setup-3.7.24.exe to C:\Users\me\.gitnest\github\laurent22\joplin\v3.7.24\Joplin-Setup-3.7.24.exe
gitnest does not run installers. Run in PowerShell:
  Start-Process -Wait -FilePath 'C:\Users\me\.gitnest\...\Joplin-Setup-3.7.24.exe'; gitnest install --confirm 'C:\Users\me\.gitnest\...\Joplin-Setup-3.7.24.exe' --origin 'https://github.com/...'
```

- **Selection.** Installers are chosen only when you ask for them: `--ext .msi` or `--ext .exe`, an extension or pattern selector (`'github/OWNER/REPO/*Setup*.exe'`), an exact asset URL, or `assets.windows.preferred_extensions`. `--asset-name` alone does not ask for them. Without a request, gitnest chooses among archives, standalone executables, and wheels; `--dry-run` lists each excluded installer with how to request it, and when only installers fit, the error says the same. For example, `gitnest install -D github/laurent22/joplin` on Windows selects `JoplinPortable.exe`. The rule applies to `gitnest download` too, so both commands pick the same asset.
- **Portable apps keep their data nearby.** Some portable executables store settings and data next to themselves, which is inside the version directory: uninstalling that version or [retention](#installed-versions) removes them. Request the setup when you want the installed app.
- **Handoff.** `install -D` downloads the installer, prints a PowerShell line, exits `0`, and writes no record. `Start-Process -Wait` waits for the installer (in Windows PowerShell 5.1 and PowerShell 7), and the `gitnest install --confirm` part then records it; the steps are joined with `;`, and paths are single-quoted with `'` doubled. `.msi` files run through `msiexec /i`. The confirm part passes `--origin` with the download URL.
- **Local installers.** `gitnest install PATH` for an installer exits `1` with the same command; outside the downloaded layout the confirm part includes `--untrusted --from 'PROVIDER/OWNER/REPO/TAG'` placeholders.
- **Confirming.** `gitnest install --confirm PATH` records a `windows_installer` install on your word, with `verified: false` and a note that the install was not verified. `--confirm --program NAME` verifies it first: Windows must list an installed program (Settings > Apps, per user or per machine) whose name contains `NAME`, ignoring case; gitnest records the matched names and versions with `verified: true`, and otherwise fails and records nothing. Pick a distinctive name: `--program code` matches many programs. Confirming works only on Windows, replaces every earlier installer record of the repository, and removes the installer file unless `--keep-source` is given. `--origin` and `--untrusted --from` work as for local installs.
- **Front ends** (programs that drive gitnest) may run the installer themselves, with their own silent switches and time limits, and then run `handoff.confirm_command` from the `--yaml` output, or call `gitnest.confirm_windows_installer()`.
- **Updates and uninstall.** Installer records cannot be updated with `--update`: install the new release with `-D` and confirm it, which replaces the old record. `gitnest uninstall NAME` removes the record and its files and notes that the program must be removed from Windows Settings.
- `gitnest list --installed` shows `verified` or `unverified` and the matched program; `--yaml` has `verified` and `programs`.

## Install kinds and records

By default, `gitnest install` only accepts paths inside the downloaded layout, `APP_DIR/{provider}/{owner}/{repo}/{tag}/{filename}`. Archives are extracted into the same `APP_DIR/{provider}/{owner}/{repo}/{tag}` directory as the downloaded asset, and AppImage files are marked executable in place.

Python wheel assets (`.whl`) can be downloaded like other release assets and installed only into an explicit virtual environment root with `gitnest install --venv PATH WHEEL.whl`. The virtual environment must contain `pyvenv.cfg`; gitnest runs that environment's Python with `-m pip install` (pip's output goes to stderr, so `--yaml` output stays parseable), records the venv, and deletes the wheel after a successful install unless `--keep-source` is used. Uninstall never removes packages from the venv, since it may have had them before; its note names the package and the exact `pip uninstall` command. Venv wheel installs cannot be updated: `--update` rejects them before downloading.

Use `gitnest install --pipx PATH` for Python application archives or wheels that expose command-line entry points. gitnest invokes `pipx` through the current Python environment, deletes the source after a successful install unless `--keep-source` is used, and passes `--suffix SUFFIX` to pipx when provided, so a second copy installs as `PACKAGESUFFIX` next to an existing one; updates keep the recorded suffix. With `--keep-source`, archive sources are also extracted into the repo/tag directory and pipx installs from that extracted directory.

Successful installs are recorded as YAML metadata in `APP_DIR/installs.yaml`, grouped by `provider/owner/repo` with multiple install records per repo. Records include the provider, the installed tag, absolute source and destination paths (relative `PATH` arguments are resolved, so uninstall works from any directory), extracted executables, created links and shortcuts, process details, notes, the pipx package name when applicable, and the [origin](#install-origin) when known. Failed pip and pipx installs are not recorded and exit `1`. For pipx installs, gitnest records the app name pipx reports (package name plus suffix, as `pipx uninstall` needs it) and the suffix; it raises if the app name cannot be determined, or if pipx reports the app as already installed (pipx then changes nothing). Uninstall runs `pipx uninstall` first and stops with nothing removed if it fails, unless pipx no longer has the app.

Use `gitnest install --untrusted --from PROVIDER/OWNER/REPO/TAG PATH` to install a local file outside the downloaded layout. `--from` is a release target with a tag and no selector; it determines the destination `APP_DIR/{provider}/{owner}/{repo}/{tag}`, and slash-containing tags replace `/` with `-` only for the directory name. Nested owners are stored in one directory with `~` between their groups, so `--from direct/acme/tools/cli/-/1.0` installs into `APP_DIR/direct/acme~tools/cli/1.0`; records, `gitnest list`, and messages show the owner as `acme/tools`, and `gitnest install APP_DIR/direct/acme~tools/cli/1.0/FILE` reads it back. Owners cannot contain `~`.

## Bare executables

A [bare executable](downloads.md#bare-executables) is a native program published as one file without an extension (kind `executable`, Linux and macOS). gitnest installs it like an AppImage: the file stays in `APP_DIR/{provider}/{owner}/{repo}/{tag}` under its asset name (an `--untrusted` local file is moved there), is marked executable, and gets the launchers you ask for. The launcher question proposes the repository name, and `--link NAME` picks the file whatever its name:

```sh
gitnest install -D github/asciinema/asciinema --link asciinema   # ~/.local/bin/asciinema
gitnest install --untrusted --from direct/acme/tool/1.2 ./tool
```

- **Native program check.** Before anything moves or links, the file must be a program for this machine: an ELF file on Linux, a Mach-O file (single or universal) on macOS, built for an architecture the host runs (natively, x86_64 under Rosetta on Apple silicon, or 32-bit x86 on x86_64 Linux). A script, a text file, or a program for another OS or architecture fails the install with an error naming the file and what it is; nothing is recorded, and after `-D` the download is kept with a retry command. `--ignore-platform` skips the architecture part only. A local file counts as a bare executable when its name has no extension (no dot, or a version-like last part); a file with another ending, such as `libtool.so`, stays unsupported.
- **No menu shortcuts.** Bare executables are command-line programs, so they get launchers only, and `shortcut_paths` stays empty. Launcher names are checked against the launcher directory only. `--icon` is accepted and not used, with a note.
- **Versions.** Updates install the new file beside the old one and move the launchers to it; `gitnest switch`, retention, promotion, and uninstall work as for AppImages. `gitnest install --update -D` keeps selecting bare executables for an app installed from one, unless you pass another `--ext`. When the launchers move between a bare executable version and a version of another kind, the target decides: switching to a bare executable removes the app's shortcuts, and switching to an archive or AppImage creates them again (a taken shortcut path fails the switch, changing nothing).
- **Listing.** `gitnest list` reports a downloaded ELF or Mach-O file without an extension as kind `executable`.

## Uninstall, update, and list

Use `gitnest uninstall NAME` to remove an installed app and clean up recorded artifacts. `NAME` can be `provider/owner/repo`, or any trailing part of it made of whole segments (`owner/repo`, `subgroup/repo` for nested owners, or the repo name) when it identifies a single installed repository; otherwise gitnest lists the matching `provider/owner/repo` names. Without `--tag` or `--id`, every installed version of the app is removed; when that is more than one, gitnest lists them and asks on an interactive terminal, `-y/--yes` skips the question, and without a terminal and without `-y` the command fails with nothing removed. `--tag TAG` and `--id ID` remove one version (see [promotion](#installed-versions)). For each version, uninstall removes recorded links and shortcuts that still point into its directory (a launcher replaced by another tool is kept and reported in a note), runs `pipx uninstall` first when a pipx app name is recorded (a failure stops the uninstall there, and the error names the versions already removed), and removes the whole `APP_DIR/{provider}/{owner}/{repo}/{tag}` directory. Use `--keep-source` to keep destination files while still removing links/shortcuts and pipx installs. For [Windows installer](#windows-installers) records gitnest removes only its record and files, and notes that the program must be removed from Windows Settings.

Use `gitnest install --update PATH` or `gitnest.update(PATH)` to update from an explicit new source. Trusted update sources must follow `APP_DIR/{provider}/{owner}/{repo}/{new-tag}/{filename}`; for local files outside `APP_DIR`, use `--untrusted --from PROVIDER/OWNER/REPO/NEW_TAG`. In update mode, `--tag` and `--id` select the installed version whose settings carry over (its kind and pipx suffix); by default the active version, else the most recently installed one. Archives, AppImages, bare executables, and standalone `.exe` files update as described in [Installed versions](#installed-versions). Updates fail before changing anything if the target tag is already installed, or if a launcher name is now taken by a file that is not a launcher of this app. pipx updates uninstall the old version before installing the new source and reuse the old pipx suffix. `--keep-source` keeps the new source and the directories of versions that retention removes. Wheels without pipx, app bundles, and Windows installer records cannot be updated.

Use `gitnest list` or `gitnest.list_apps()` to inspect downloaded and installed apps under `APP_DIR`. The default view scans `APP_DIR/{provider}/{owner}/{repo}/{tag}` for known providers (other directories in `APP_DIR`, such as software gitnest did not download, are ignored) and overlays install metadata; each tag directory is one downloaded item with top-level content counts, and each installed metadata record is shown as a separate starred row; `active` marks the version whose launchers are in use, and a warning names the `gitnest switch` command that completes an interrupted switch. Use `gitnest list --installed` to show metadata-installed records only, including records whose destination is missing. Human output uses Rich panels grouped by provider, owner, and repo; add `--yaml` for the same grouped structure as data (a `providers` list, each with `name` and `owners`).

## Cleaning downloads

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

## Installed versions

gitnest keeps several installed versions of an app side by side. The **active** version is the one that owns the app's launchers and user-menu shortcuts; a version without launchers is inactive, and gitnest never calls it active, since it cannot tell whether you use it. `gitnest list --installed` marks active versions.

```sh
gitnest install --update -D github/sharkdp/fd   # v10.2.0 becomes active; v9.0.0 stays, inactive
gitnest switch fd v9.0.0                        # roll back: the launchers run v9.0.0 again
gitnest uninstall fd --tag v10.2.0              # remove one version
gitnest uninstall fd -y                         # remove every version
```

- **Updates keep the previous version.** For archives, AppImages, bare executables, and standalone `.exe` files, `gitnest install --update` installs the new version beside the installed ones, moves the active version's launchers to it, and then applies `KEEP_VERSIONS`. The old version is untouched until the new one is installed and active: if the switch fails, the new version's files and record are removed and the old version stays active. `--no-links` installs the new version inactive. pipx updates still replace the old version.
- **`gitnest switch NAME TAG`** moves the launchers and shortcuts of the active version to the installed version `TAG`, keeping their names. Each launcher runs the same executable inside `TAG`: the same relative path for archives, and `TAG`'s own file for AppImages, bare executables, and standalone `.exe` files, whatever its versioned name (moving from such a file to an archive, each launcher picks the archive executable its name matches, as `--link NAME` does). Bare executable versions have no shortcuts, so a switch to one removes the app's shortcuts and a switch back creates them. Every check runs first: a missing executable, a launcher name held by a file that is not a launcher of this app, or a kind that cannot switch (pipx, venv wheels, system packages, Windows installers, app bundles) fails with nothing changed. `-l NAME:PATH` gives `TAG` exactly those launchers. With no active version, gitnest asks which executables get launchers on an interactive terminal; otherwise pass `-l`. Switching to the active version changes nothing, unless `--icon` gives it a new [shortcut icon](#shortcut-icons).
- **Side-by-side installs.** Installing another version of an app that has an active version, without `--update`, installs it inactive: no launchers, no launcher questions, and a note suggesting `gitnest switch`. Explicit `-l` options still create launchers.
- **Retention.** `KEEP_VERSIONS` (default `3`, `null` for no limit) bounds how many versions of an app stay installed. After an install or update adds a version, gitnest uninstalls the oldest inactive versions by install time; it never removes the active version, and versions of kinds that cannot switch neither count nor get removed. A version it cannot remove stays installed with a note.
- **Promotion.** `gitnest uninstall NAME --tag TAG` of the active version moves the launchers to the most recently installed remaining version and reports that it is now active. When another version stays active (with launchers of other names), nothing is promoted. When that is impossible (for example its executable is missing), the uninstall still succeeds, no version is active, and the output says why and suggests `gitnest switch`.
- **Interrupted switches.** A switch rewrites the launchers first and saves the records last. If it is interrupted in between, `gitnest list` warns that the launchers run another version than recorded and names the `gitnest switch` command that completes it; gitnest never repairs it on its own.

## Apps without a forge

Apps published outside a supported forge (SourceForge, a vendor website, a file-sharing link) use the built-in `direct` provider. Download the file yourself, then install it with `OWNER` as the publisher and `REPO` as the app name:

```sh
gitnest install --untrusted --from direct/acme/tool/1.2 \
  --origin https://sourceforge.net/projects/tool/files/tool-1.2.AppImage ./tool-1.2.AppImage
gitnest install --update --untrusted --from direct/acme/tool/1.3 ./tool-1.3.AppImage
gitnest uninstall tool -y
```

`direct` apps live in `APP_DIR/direct/{owner}/{repo}/{tag}` and update, uninstall, and list like any other provider. gitnest cannot download them: `gitnest download direct/...` and `gitnest install -D direct/...` fail and show the install command to use. A configuration entry named `direct` never defines a custom provider.

## Install origin

Every install record has an optional `origin` saying where the file came from. Pass `--origin TEXT` (a URL, or a short description such as `sourceforge` or `USB stick from vendor`) to any local install, including `--untrusted`, `--update`, and `--confirm`. `install -D` records the downloaded asset or source archive URL itself and rejects `--origin`; for `.deb`/`.rpm` and Windows installer handoffs, the printed `--confirm` command carries that URL as `--origin`. Updates record only the origin of the new version; the old one is never carried over. `gitnest list --installed` shows `from=HOST` for URL origins and the text otherwise; `--yaml` shows the full value. The origin is informational: gitnest never fetches it. Records written before this field existed show no origin.

## Launchers and PATH

Link creation creates command launchers (symlinks, or `NAME.cmd` wrappers on Windows) in the launcher directory and user-menu shortcuts for the current platform. The launcher directory is `BIN_DIR` from the configuration when set, else `$XDG_BIN_HOME`, else `~/.local/bin` (`%USERPROFILE%\.local\bin` on Windows), the same directory pipx and uv use. Use repeatable `--link NAME:PATH` to create exact links and skip auto-detection (`PATH` is relative to the installed version; a bare file name must match exactly one file in it). If no link option is provided and stdin is a TTY, gitnest lists the detected executables, asks which ones get launchers, and then asks each launcher name, proposing the repository name (or `REPO-STEM` when several are selected); Enter accepts the proposal, and an invalid, repeated, or taken name is asked again. Each launcher gets a user-menu shortcut of the same name, and the install output lists both; [bare executables](#bare-executables) get launchers only. Non-interactive installs create no links; use `--no-links` to skip link creation entirely. Updates move the active version's launchers to the new version without asking.

Because the launcher directory is shared, gitnest never overwrites a file there. All launcher and shortcut names are checked before any is created; if one is taken (including by a broken link), the install fails naming the file, creates no launchers, keeps the source, and removes the files it extracted, so you can retry with another `--link NAME:PATH` or `--no-links`.

### Launchers named without a path

`--link NAME` names a launcher without naming its executable, so one command works for every platform and release. gitnest resolves each such link on its own, among the executables it would offer in the launcher question (the AppImage, bare executable, or standalone `.exe` itself, or the executables detected in an extracted archive):

1. the executable whose file name is `NAME`, ignoring case, `.AppImage`, and the Windows suffixes `.exe`, `.bat`, `.cmd`, and `.ps1`, when exactly one matches;
2. otherwise the only executable, when exactly one is detected.

```sh
gitnest install -D github/BurntSushi/ripgrep -l rg      # rg on Linux and macOS, rg.exe on Windows
gitnest install -D github/laurent22/joplin -l joplin     # Joplin-3.7.24.AppImage, the only executable
gitnest install -D github/astral-sh/uv -l uv -l uvx      # each name picks its own executable
gitnest install -D github/OWNER/REPO -l tool -l helper:libexec/helper
```

Name matching comes first because archives often hold executable helpers (shared libraries, scripts) beside the program. When neither rule picks exactly one executable, the install fails before creating any launcher, names the link, lists the detected executables relative to the installed version (or says none were detected), and suggests `--link NAME:PATH`; the source is kept, extracted files are removed, and nothing is recorded. The launcher follows the same name and conflict rules as `NAME:PATH`, and the install record stores the resolved executable, so updates and `gitnest switch` treat it like any other launcher. `gitnest switch NAME TAG -l NAME` resolves the name among TAG's executables the same way.

Installs that create no launchers (pipx apps, `--venv` wheels, and `.app` bundles) and the handed-off kinds (Windows installers and system packages) ignore `--link` in both forms.

### Shortcut icons

On Linux, each user-menu shortcut (`~/.local/share/applications/gitnest-NAME.desktop`) shows the app's own icon when gitnest finds one, so the menu, dock, and task switcher no longer show a generic icon. `Name` stays the launcher name and `Exec` runs the launcher's executable.

- **AppImages.** gitnest reads the AppImage's root desktop entry and the icon it names (a root `.svg`, `.png`, or `.xpm` image, else `.DirIcon`) and stores a copy as `.gitnest-icon.EXT` in the installed version's directory. The shortcut also takes `StartupWMClass` (which groups the running window under its launcher) and `Categories` (the menu section) from that entry. To read them, gitnest runs the AppImage's runtime with `--appimage-extract` in a temporary directory, extracting only those files; the app itself does not start. This happens only when the install creates launchers: `--no-links`, an install without launchers, or a taken launcher name runs nothing. When the icon cannot be read (a type 1 or damaged AppImage, one built for another architecture, a missing icon, or a run longer than 30 seconds), a note says why, the shortcut has no icon, and the install still succeeds.
- **Archives.** gitnest uses an icon the release ships for a linked executable, in place: one named by a desktop entry in the archive whose `Exec` runs that executable (which also provides `StartupWMClass` and `Categories`), otherwise the only app icon under `share/icons/hicolor/`, preferring `scalable`, then the largest size. Command-line archives such as ripgrep ship neither, so their shortcuts have no icon and no note is shown.
- **`--icon PATH`** on `gitnest install` (with or without `-D`, including `--update`) and `gitnest switch` sets the icon and replaces detection, including `StartupWMClass` and `Categories`. A relative `PATH` names a file inside the installed version; an absolute or `~` path is copied into it as `.gitnest-icon.EXT` (if the release itself has a file of that name, the install fails before changing anything). The file must be a `.png`, `.svg`, or `.xpm` image; another type or a missing file fails before any launcher, shortcut, or record changes. `--icon` with `--no-links` is a usage error.

Each installed version keeps its own icon, so icons follow the active version: an update or `gitnest switch` rewrites the shortcuts with the new version's icon. An update detects the new release's icon, except that an icon set with `--icon` is copied into the new version unless you pass another `--icon`. Versions installed before gitnest recorded icons, and versions installed side by side without launchers, have none; `gitnest switch NAME TAG --icon PATH` gives one to any version, and with the active `TAG` it only rewrites its shortcuts. Uninstalling a version removes its stored icon with its directory; `--keep-source` keeps it with the other files. The install and switch output shows `Icon PATH (from SOURCE)`, and `--yaml` results carry `icon_path` and `icon_source` (see [YAML output](yaml-output.md#install-result)).

Windows Start Menu `.cmd` files and macOS `.command` scripts cannot carry icons: there `--icon` is accepted, ignored, and reported in a note, so scripts can pass it on every platform.

Use `gitnest ensurepath` or `gitnest.ensure_path()` to ensure the launcher directory is available on `PATH` (many Linux distributions already include `~/.local/bin`; macOS and Windows do not). On Linux and macOS, gitnest detects the current shell and appends to the matching user shell file. On Windows, gitnest updates the current user's PATH registry entry and falls back to the PowerShell profile if registry updates are unavailable.

## Installation safety

`gitnest install` accepts local paths; with `-D` it downloads a release target or URL into `APP_DIR` first.
Check what `-D` would pick with `--dry-run`.
`--untrusted` permits sources outside the downloaded layout; it is not a sandbox.
Only install assets you trust: the executables you install run as you when you start them.
[Verification](#verifying-downloads) proves a file is the one the release published, not that the release is safe.
gitnest never runs `sudo` or Windows installers; `.deb`/`.rpm` and installer installs happen only when you run
the printed command, and package scripts and installers then run with the rights you give them.
Updates of archives, AppImages, and standalone `.exe` files keep the old version until the new one is active,
so `gitnest switch` rolls back; pipx updates uninstall the old version first and have no rollback.
Uninstall normally removes the entire recorded repo/tag directory; `--keep-source`
preserves destination files but still removes launchers, metadata, and pipx apps.
