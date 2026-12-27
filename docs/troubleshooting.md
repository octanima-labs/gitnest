# Troubleshooting

## Common problems

**The command is not found after an install.** The launcher directory (`~/.local/bin`
by default) is not on your `PATH`. Run `gitnest ensurepath`, then open a new shell.

**"API rate limit exceeded".** github.com allows 60 API requests per hour without a
token, and each download costs one. Set `github.token` (or `NAME.token` for a custom
provider) with `gitnest config`, or export `GH_TOKEN`; see [Tokens](configuration.md#tokens).

**"github rejected the token from GITHUB_TOKEN".** A token exported in the environment
takes precedence over `github.token`, and this one is invalid or expired. Fix or unset
the variable (`env -u GITHUB_TOKEN gitnest ...`).

**"Not found on github: ..." for a repository you can open in the browser.** Private
repositories need a token with access. Tags match exactly: `v1.2.0` is not `1.2.0`;
check with `gitnest tag list github/OWNER/REPO`.

**No asset fits, or several do.** Run the same command with `--dry-run` to see the
detected platform and every asset with the reason it was kept or excluded. Narrow a tie
with `--asset-name`, `--ext`, or a pattern such as `'github/OWNER/REPO/*musl*.tar.gz'`;
see [Choosing the asset for your machine](downloads.md#choosing-the-asset-for-your-machine).
Without a terminal, ties fail instead of asking.

**"... is not a Linux program" (or "not a macOS program").** The selected asset has no
extension, so gitnest took it for a [bare executable](downloads.md#bare-executables), but
the file is a script, a text file, or a program for another OS or architecture. The
download is kept. Pick another asset with `--ext`, `--asset-name`, or a pattern; for a
program built for another architecture that runs here through emulation, pass
`--ignore-platform`.

**"SHA-256 mismatch for FILE: expected ... (SOURCE), got ...".** The file differs from the
digest named in parentheses (`user`, `forge`, or `checksum-file NAME`), so nothing was
installed. A new download is discarded; a reused one is removed unless an installed
version uses it (the error says which). Rerun the suggested `gitnest install -D` command:
a corrupted or truncated download is fetched again. If it fails again, the published
file and its digest disagree; report it to the publisher. For a local file, check the
digest you passed with `--sha256`; your file is kept. See
[Verifying downloads](installing.md#verifying-downloads).

**"Checksum files disagree about FILE".** Two checksum files of the release (or one file
listing it twice) give different hashes, so gitnest cannot tell which one is right and
downloads nothing. Compare them on the release page and pass the digest you trust with
`--sha256`.

**"No SHA-256 digest is available for FILE ... verification is required".**
`--require-digest` or `REQUIRE_DIGEST: true` is in effect, and the release publishes no
forge digest (assets uploaded before June 2025) and no checksum file listing the file, or
the file is a source archive or a local file. Pass `--sha256` with a digest from a source
you trust, or run once without required verification.

**"Could not read the checksum file ..." or "Checksum file ... is larger than 1 MiB".**
The release publishes checksum files, but one could not be used, so gitnest refuses to
install unverified even without `--require-digest`. Retry later, or pass `--sha256`.

**"Another download saved FILE first".** Two gitnest runs downloaded the same file at
once. The first one's file was kept; rerun the command to verify and reuse it.

**"Could not save FILE: gitnest publishes verified downloads with a hard link".** `APP_DIR`
is on a file system without hard links (FAT, exFAT, some network shares). Set `APP_DIR` to a
directory on another file system with `gitnest config`.

**"no matches found" from zsh.** Quote release targets that contain `*`, `?`, or `[`
so the shell passes them to gitnest unchanged.

**The repository "has only pre-releases".** Pass `--pre`, or name a tag in the target.
See [Release channels](downloads.md#release-channels).

**A launcher name is taken.** gitnest never overwrites files in the shared launcher
directory, so the install stops before creating any launcher. Pick another name with
`--link NAME:PATH`, or install with `--no-links`.

**"already installed" on update.** The target release is installed. If it is inactive,
the error names the `gitnest switch NAME TAG` command that activates it.

**A `.deb` or `.rpm` install exits 0 but `gitnest list` does not show it.** gitnest never
runs `sudo`. Run the printed command: it installs the package and then records it with
`gitnest install --confirm`. See [System packages](installing.md#system-packages-deb-and-rpm).

**A Windows installer download exits 0 but `gitnest list` does not show it.** gitnest
never runs installers. Run the printed PowerShell command: it runs the installer, waits,
and then records it with `gitnest install --confirm`. See
[Windows installers](installing.md#windows-installers).

**A Windows installer record says `unverified`.** It was confirmed on your word, so the
install may have failed or been cancelled. Check Windows Settings > Apps; next time pass
`--program NAME` to `--confirm` so gitnest records the install only when Windows lists
the program. `gitnest uninstall NAME` removes a wrong record.

**`-D` picks a portable `.exe` instead of the setup.** Installers are selected only on
request: pass `--ext .exe`, `--ext .msi`, or a pattern such as
`'github/OWNER/REPO/*Setup*.exe'`. `--dry-run` lists excluded installers with the reason.

**A pip or pipx install fails.** gitnest exits 1, records nothing, and keeps the source;
the error names the command and its exit code, and the pip or pipx output above it says
why. After `-D`, the error also shows the downloaded file and the retry command. If a
pipx update failed, the previous version was already removed: install it again.

**`gitnest list` warns that launchers run another version.** A switch was interrupted;
run the `gitnest switch` command the warning names.

**"Unknown provider" for a URL on your own forge.** Add a
[custom provider](configuration.md#custom-providers); the error shows the entry to add.

**The configuration file is malformed.** `gitnest config` opens it for repair even when
it does not parse; `--help` keeps working meanwhile.

**"uses format version N, which this gitnest version does not read".** The install
records in `APP_DIR/installs.yaml` were written by an incompatible gitnest version.
Uninstall those apps with the version that wrote them, or remove the file and the
app directories it lists, then reinstall.

## Errors and exit codes

`gitnest track URL` requires a commit URL such as
`https://github.com/OWNER/REPO/commit/SHA`, not the repository homepage.
Alternatively, pass a commit ID with `gitnest track --repo github/OWNER/REPO SHA`.

When a provider rejects a request, the error names the provider instance and the
likely cause: a missing owner, repository, or tag (tags match exactly; private
repositories also need a token), a rejected token (named by its source: the
environment variable or the configuration key), or an exhausted rate limit, with the
token key to set (`github.token`, or `NAME.token` for a custom provider) and, for
github.com and gitlab.com, the variable (`GH_TOKEN`, `GITLAB_TOKEN`).

Command failures print `[!] ...` to stderr without a Python traceback (shown
with `--verbose`), followed by hints such as the kept download and the retry
command, including when `--yaml` is used. Exit codes are `0` for success/help,
`1` for command failures, `2` for argument-parser errors, and `130` for Ctrl-C.
A failed command writes nothing to stdout, even with `--yaml`; see
[YAML output](yaml-output.md) for what programs can rely on. An interrupted or failed download leaves no partial file behind, so the next
run downloads it again. Library calls still raise their original exceptions.
