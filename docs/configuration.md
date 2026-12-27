# Configuration

Configuration is managed by Confease in the platform's standard locations:

- **User file** (editable): `conf.yaml` in the per-user config directory, e.g.
  `~/.config/gitnest/conf.yaml` on Linux and macOS (or `$XDG_CONFIG_HOME/gitnest/conf.yaml`);
  Windows uses its native per-user config directory.
- **System files** (read-only): `gitnest/conf.yaml` in each `$XDG_CONFIG_DIRS` entry
  (default `/etc/xdg/gitnest/conf.yaml`), useful for machine-wide settings.

Precedence is user file > system files > built-in defaults.
`gitnest config --yaml` prints the resolved user path and the system files that exist. `token` may be null;
unauthenticated requests are still attempted when possible. Set a token to raise
rate limits and to reach private repositories.

Use `gitnest config` to open the user file in Confease's embedded terminal editor,
including malformed files that need repair. An interactive terminal is required.
Press **F2/F3** to validate and save or **Ctrl-Q** to cancel without changing the file.
When the file is missing, the editor opens with the built-in defaults as comments;
uncomment a setting (and its parent section) to override it. The file is created
only on acceptance. Defaults are not copied into an existing file.
The command reports the configuration path on return, plus any existing system files
(their values still apply below yours); `--yaml` returns only `path` and `system_paths`,
not configuration values or an assertion that changes were saved.

```yaml
APP_DIR: ~/.gitnest
BIN_DIR: null      # launcher directory; null means $XDG_BIN_HOME, else ~/.local/bin
KEEP_VERSIONS: 3   # installed versions kept per app; null keeps every version
REQUIRE_DIGEST: false  # true refuses files without an expected SHA-256 digest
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

`REQUIRE_DIGEST: true` makes `--require-digest` the default of `gitnest download` and
`gitnest install`: a file without an expected SHA-256 digest (`--sha256`, the forge digest,
or a checksum file of the release) fails before it is downloaded or installed, and local
files need `--sha256`. It also starts the interactive install panel's Require digest toggle
on. Values other than `true`, `false`, or null fail naming the setting. See
[Verifying downloads](installing.md#verifying-downloads).

## Asset preferences

`assets.<os>` holds per-OS preferences for platform-based asset selection (`linux`, `windows`, or `macos`; the target OS chooses the list, so `--os windows` uses the Windows one):

- `preferred_extensions`: asset kinds tried in order, as if each were `--ext`. The first kind that fits this machine wins; when none fits, selection works as without preferences. Kinds not installable on that OS (such as `.exe` under `linux`) are ignored and shown by `--dry-run`. Under `linux`, `.deb` and `.rpm` entries are allowed and are skipped (with a `--dry-run` note) unless this machine's distribution supports them; see [System packages](installing.md#system-packages-deb-and-rpm). Under `linux` and `macos`, `executable` (no dot) prefers [bare executables](downloads.md#bare-executables), program files without an extension; under `windows` it is ignored.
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

## Custom providers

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

## Tokens

Each provider instance has its own token: `github.token` for github.com,
`gitlab.token` for gitlab.com, `gitea.token` for gitea.com, and `NAME.token` for a
custom provider `NAME`. gitnest sends a token only to its own instance's web and API
hosts (for github.com, `github.com` and `api.github.com`; for gitlab.com, `gitlab.com`), never to other hosts or to
the download hosts that release files redirect to.

### Tokens from the environment

The built-in github.com and gitlab.com instances also read their token from the
environment, under the names the `gh` and `glab` CLIs use:

| Instance   | Variables, in order of precedence | Then        |
| ---------- | --------------------------------- | ----------- |
| github.com | `GH_TOKEN`, `GITHUB_TOKEN`        | `github.token` |
| gitlab.com | `GITLAB_TOKEN`                    | `gitlab.token` |

A variable takes precedence over the configuration file, so CI jobs, containers, and
one-off runs need no `conf.yaml` and can override a stored token without editing it.
Surrounding whitespace is ignored, and an empty variable counts as unset. The variables
follow the same scope as the configured tokens: `GH_TOKEN` and `GITHUB_TOKEN` go only to
`github.com` and `api.github.com`, `GITLAB_TOKEN` only to `gitlab.com`. No variable
supplies the token of gitea.com or of a custom provider (GitHub Enterprise and
self-managed GitLab included, so `GH_ENTERPRISE_TOKEN` is not read); use `NAME.token`.

`gitnest -v ...` logs which source supplied each instance's token (`Using github token
from GH_TOKEN`), never its value. A rejected token is reported with its source, so a
stale exported token is easy to spot.

**Exported tokens are used.** A token exported for other tools, such as the
`GITHUB_TOKEN` of a CI job, is sent to github.com for gitnest's read requests. To keep
it from gitnest for one run, unset it: `env -u GH_TOKEN -u GITHUB_TOKEN gitnest ...`.

Release assets and source archives download through the provider API, so with a
token that grants access, private repositories download like public ones. Downloaded
file names and install records still use the browser URLs (`.../releases/download/...`,
`.../archive/refs/tags/TAG.zip`). Each download costs one API request, which counts
against the rate limit (60 requests per hour without a token on github.com).
