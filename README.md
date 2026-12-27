# gitnest

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/octanima-labs/gitnest/main/docs/logo_with_title_white.png">
    <img src="https://raw.githubusercontent.com/octanima-labs/gitnest/main/docs/logo_with_title.png" alt="gitnest" height="180">
  </picture>
</p>

<p align="center"><em>Grab the release. Give it a home.</em></p>

gitnest installs apps from GitHub and GitLab releases. Point it at a repository and it
picks the release asset that fits your machine, installs it under `~/.gitnest` with a
launcher on your `PATH`, and remembers it, so you can update, roll back, or uninstall
later. It is for the tools that ship as release downloads rather than through your
package manager.

- **Picks the right file**: OS, architecture, and Linux libc are matched against asset
  names, with fallbacks such as musl on glibc and Rosetta on Apple silicon. `--dry-run`
  shows every asset and why it was kept or excluded.
- **Installs most release formats**: archives, AppImages, Windows executables, Python
  apps through pipx or into a virtual environment. `.deb`/`.rpm` packages and Windows
  installers are handed to you with one copy-paste command that installs and then
  records them; gitnest never runs `sudo` or installers.
- **Keeps versions side by side**: updates install beside the old version and move the
  launchers to it; `gitnest switch` rolls back instantly.
- **Respects your system**: launchers never overwrite existing files, and uninstall
  removes only what gitnest recorded.
- **Verifies what it installs**: every file is checked against a SHA-256 digest from
  `--sha256`, the forge, or the release's checksum files before it is installed;
  `--require-digest` refuses files without one.
- **Works for humans and scripts**: an interactive terminal interface, a stable
  `--yaml` output schema, and a Python library.

Providers: github.com, gitlab.com, GitHub Enterprise and self-managed GitLab (as custom
providers), and `direct` for apps you download by hand. Gitea is not supported yet.

## Installation

```sh
pipx install gitnest
gitnest ensurepath   # once: put the launcher directory (~/.local/bin) on PATH
```

gitnest needs Python 3.11 or newer and runs on Linux, macOS, and Windows. See
[Installation](https://octanima-labs.github.io/gitnest/installation.html)
for other options, upgrades, and removal.

## Quickstart

```sh
gitnest install -D github/sharkdp/fd/v10.1.0   # a release, asset picked for this machine
gitnest install --update -D github/sharkdp/fd  # newest stable release, installed beside it
gitnest switch fd v10.1.0                      # roll back: the launchers run v10.1.0 again
gitnest list --installed                       # what is installed, and which version is active
gitnest uninstall fd -y                        # remove every installed version
```

Commands take a **release target**, `PROVIDER/OWNER/REPO[/TAG][/SELECTOR]`, or a URL:

```sh
gitnest install -D github/astral-sh/uv/0.5.0              # a specific release
gitnest install -D github/OWNER/REPO/.AppImage            # prefer a kind, like --ext
gitnest install -D 'github/OWNER/REPO/*musl*.tar.gz'      # an asset-name pattern (quote it)
gitnest install -D https://gitlab.com/gitlab-org/cli      # URLs work too
gitnest download --dry-run github/OWNER/REPO              # what would be picked, and why
gitnest release latest github/astral-sh/uv                # inspect releases and tags
```

Run `gitnest` without a command for the interactive interface: browse installed and
downloaded apps, switch versions, uninstall, clean downloads, or install a new app.

Every command documents itself: `gitnest --help`, `gitnest install --help`.

## Scripting and Python

Add `--yaml` to any command for one YAML document on stdout; messages and progress go
to stderr, and the exit status tells the outcome: `0` success, `1` failure (stdout stays
empty; a failed pip or pipx install too), `2` usage error, `130` interrupted. A
`.deb`/`.rpm` or Windows installer handoff is a success that records nothing, recognized
by its `handoff` key. Documented fields are stable within a schema number
(`gitnest --yaml --version`).

```sh
gitnest install --yaml -D github/sharkdp/fd > result.yaml
```

```python
import gitnest

result = gitnest.install_from_url("github/sharkdp/fd")
gitnest.switch("fd", "v10.1.0")
release = gitnest.Github(owner="astral-sh", repo="uv").get_latest_release()
```

## Configuration

`gitnest config` opens `~/.config/gitnest/conf.yaml` (on Linux) in a terminal editor.
Set a `github.token` to raise the API rate limit (60 requests per hour without one) and
to reach private repositories; add entries for GitHub Enterprise or self-managed GitLab
servers; choose preferred asset kinds per OS; move `APP_DIR` or the launcher directory.
`GH_TOKEN`/`GITHUB_TOKEN` (github.com) and `GITLAB_TOKEN` (gitlab.com) take precedence
over the file, as with `gh` and `glab`; no variable applies to other instances.

## Safety

- Only install assets you trust. `--untrusted` allows files from outside gitnest's
  download directory; it is not a sandbox.
- `.deb`/`.rpm` and Windows installer installs happen only when you run the printed
  command, and package scripts and installers then run with the rights you give them.
  Check what `-D` picks with `--dry-run` first.
- Updates of archives, AppImages, and standalone `.exe` files keep the old version until
  the new one is active, so `gitnest switch` rolls back; pipx updates replace the old
  version and have no rollback.
- Uninstall removes the version's whole `APP_DIR/PROVIDER/OWNER/REPO/TAG` directory
  unless `--keep-source` is given.

## Documentation

Read the documentation at <https://octanima-labs.github.io/gitnest>:

- Guides: [CLI usage](https://octanima-labs.github.io/gitnest/cli.html),
  [interactive interface](https://octanima-labs.github.io/gitnest/interactive.html),
  [downloads and asset selection](https://octanima-labs.github.io/gitnest/downloads.html),
  [installing and managing apps](https://octanima-labs.github.io/gitnest/installing.html),
  [configuration](https://octanima-labs.github.io/gitnest/configuration.html),
  [troubleshooting](https://octanima-labs.github.io/gitnest/troubleshooting.html).
- Reference: [YAML output](https://octanima-labs.github.io/gitnest/yaml-output.html),
  [library usage](https://octanima-labs.github.io/gitnest/library.html), and the
  [API reference](https://octanima-labs.github.io/gitnest/api.html), generated from the docstrings.
- [Changelog](https://github.com/octanima-labs/gitnest/blob/main/CHANGELOG.md) and
  [issues](https://github.com/octanima-labs/gitnest/issues).

The site is built from [`docs/`](https://github.com/octanima-labs/gitnest/tree/main/docs)
for each release; build it locally with `hatch -e docs run build`.

## License

[MIT](https://github.com/octanima-labs/gitnest/blob/main/LICENSE)
