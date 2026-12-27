# Downloads and asset selection

Downloads are saved under `APP_DIR/{provider}/{owner}/{repo}/{tag}/{filename}`, for example `~/.gitnest/github/astral-sh/uv/0.5.0/uv-x86_64-unknown-linux-gnu.tar.gz`. `APP_DIR` defaults to `~/.gitnest` on every OS and is managed by gitnest; set `APP_DIR` in the configuration to move it. `{provider}` is `github`, `direct` (see [Apps without a forge](installing.md#apps-without-a-forge)), or the name of a configured custom provider, so the same `owner/repo` on two providers never shares a directory. If a tag contains `/`, only the directory name replaces `/` with `-`; API lookups still use the exact tag.

## Release targets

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

URLs are accepted by `download`, `install -D`, `tag`, `release`, and `track` (commit URLs). A URL resolves to `github` or `gitlab` only on `github.com` or `gitlab.com` (with or without `www.`); a URL on any other host resolves to the custom provider whose `url` matches it (see [Custom providers](configuration.md#custom-providers)), and otherwise fails with the configuration entry to add. GitHub and GitHub Enterprise URLs accept the canonical forms `/commit/SHA`, `/releases/tag/TAG`, `/releases/latest`, `/releases/download/TAG/FILE`, `/archive/refs/tags/TAG.ext`, and `/tree/TAG`. A release asset URL (`/releases/download/TAG/FILE`) downloads exactly that file; an archive URL downloads the source archive. Neither accepts selection options. GitLab URL forms are listed in [GitLab](#gitlab).

## GitLab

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

## Choosing the asset for your machine

For repository, release, and tag targets, `gitnest download` and `gitnest install -D` pick the release asset that fits this machine:

1. Checksum, signature, certificate, SBOM, and attestation files are ignored, and a target's pattern selector keeps only matching names.
2. Only kinds gitnest can install on the target OS are considered (Linux: AppImage, `.tar`, `.tar.gz`, `.tgz`, `.zip`, `.whl`, and [bare executables](#bare-executables); Windows: `.zip`, `.exe`, `.msi`, `.whl`; macOS: `.tar`, `.tar.gz`, `.tgz`, `.zip`, `.whl`, and bare executables). `--ext EXT`, an extension selector, or a pattern ending in an extension restricts this to one kind.
3. `--asset-name SUBSTR` keeps assets whose name contains `SUBSTR`; `--asset-name ^SUBSTR` excludes them. The option is repeatable and case-insensitive.
4. Assets are matched on whole name tokens for the OS (`linux`, `windows`/`win`/`msvc`, `macos`/`darwin`/`apple`), the architecture (`x86_64`/`amd64`/`x64`, `arm64`/`aarch64`, `x86`/`i686`, `armv7`/`armhf`), and, on Linux, the libc (`gnu`, `musl`). Wheels are matched by their Python compatibility tags.
5. Fallbacks: Linux glibc accepts musl builds; macOS arm64 accepts universal, then x86_64 (Rosetta) builds; Windows arm64 accepts x64 builds; 64-bit x86 hosts accept 32-bit x86 builds only when no 64-bit build fits. Assets that name no OS are used only when no OS-specific asset fits.
6. When a bare executable and an asset of another kind both remain, the other kind wins.

The platform is detected from the machine, including Apple silicon under Rosetta and Windows ARM64 running x64 Python. Override it with `--os linux|windows|macos` and `--arch x86_64|arm64|x86|armv7` (aliases such as `darwin`, `amd64`, and `aarch64` are accepted).

Overrides are for downloading. `gitnest install` refuses a file whose name marks another OS, architecture, or libc than this machine, using the same rules and fallbacks as selection (so a musl build on glibc or a 32-bit x86 build on x86_64 is accepted, and names without platform tokens, such as source archives and pure-Python wheels, fit anywhere). With `-D` the check runs before downloading, and for updates before the old install is removed. Pass `--ignore-platform` to install such a file anyway, for example under Wine or emulation.

Configured preferences (see [Asset preferences](configuration.md#asset-preferences)) then decide among valid choices: `preferred_extensions` for the target OS are tried in order as if each were `--ext`, so the architecture and libc ranking happens within the preferred kind, and `preferred_variants` break any remaining tie. `--ext` or a selector that sets the kind replaces the extension preferences; patterns and `--asset-name` filters still apply first.

If several assets still fit, gitnest asks you to choose on an interactive terminal and otherwise fails with the candidate list. If none fit, it lists every asset with the reason it was excluded, including formats gitnest cannot install yet such as `.tar.xz`, `.tar.zst`, `.deb`, or `.dmg`. When `--ext` or an extension selector is an archive format and the release has no asset of that kind, gitnest downloads the repository source archive instead (patterns never do). `--dry-run` prints the detected platform, every asset with its status, and the result without downloading; add `--yaml` for the same report as data.

For a single selected file, the dry run also reports the digest it would be verified against (see [Verifying downloads](installing.md#verifying-downloads)): a `Digest:` line with the expected SHA-256 and its source (`user`, `forge`, or `checksum-file NAME`), or that none is available and the file would be unverified, or refused with `--require-digest`. To find it, the dry run reads the release's checksum files into memory; it never downloads the file and writes nothing. A conflict or an unreadable checksum file fails the dry run as it would fail the download. With `--yaml` this is the `digest` mapping of the [Dry-run report](yaml-output.md#dry-run-report); ties and no-match results report `digest: null`.

### Bare executables

Many Rust and Go projects publish each build as a single program file without an extension, such as `asciinema-x86_64-unknown-linux-gnu` and `asciinema-aarch64-apple-darwin`. On Linux and macOS, gitnest treats such a release asset as a bare executable when:

- its name has no extension: it contains no dot, or the text after its last dot is a version part (all digits, or containing `-` or `_`, as in `tool-1.2.3-linux-amd64`). Names with any other ending, known or not (`.so`, `.vsix`, `.img`), are not bare executables;
- it is not a checksum or signature file;
- its name identifies an OS (`linux`, `darwin`, `apple`, `macos`, ...). Names such as `LICENSE` or `install` are listed by `--dry-run` as naming no OS.

Bare executables rank by OS, architecture, and libc like every other kind, and lose ties to the other kinds. So a release that ships `tool-linux-amd64.tar.gz` next to `tool-linux-amd64` keeps selecting the archive, while a native bare executable wins over:

- an asset that names no OS, such as `completions.tar.gz` or `man.zip`;
- a 32-bit x86 build on x86_64, an x86_64 build under Rosetta on Apple silicon, or a musl build on a glibc host.

Request the kind explicitly with `--ext executable`, `executable` in [`preferred_extensions`](configuration.md#asset-preferences), or a pattern; a pattern also reaches bare files whose names name no OS:

```sh
gitnest install -D github/asciinema/asciinema --link asciinema
gitnest download --ext executable github/OWNER/REPO
gitnest install -D 'github/asciinema/asciinema/*-linux-musl'
gitnest download 'github/OWNER/REPO/tool-*'           # tool-x86_64, which names no OS
```

`executable` has no selector form (a last segment `executable` is part of the tag) and never falls back to the source archive. Windows runs no file without an extension: there `--ext executable` matches nothing and points to standalone `.exe` files, and a preference entry is ignored. See [Bare executables](installing.md#bare-executables) for what the install does.

## Release channels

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
