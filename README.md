# GTR - Git Toolkit for Remotes

CLI and library to interact with different repository providers' APIs.

Functionalities:

- [ ] Check releases (tags)
- [ ] Check assets inside a tag
- [ ] Download asset (latest or specific version)
- [ ] "Install" asset. Download and performs some actions to make the tool executable.
- [ ] track commits


Remotes:

- [ ] Github
- [ ] Gitlab
- [ ] Gitea

## Installation

## Usage

### Library usage

```python
from gtr import Github, Remote, ensure_path, install


my_repo = Github(owner='owner', repo='repo')

remote = Remote.parse_url(url) # Deduce provider, owner, and repo.

my_repo.list_releases()
my_repo.list_tags()
download = my_repo.download_asset(tag=None, ext='.tar.gz')
install(download)
ensure_path()
```

### CLI usage

```text
gtr track URL [URL ...]
gtr track --owner OWNER --repo REPO SHA [SHA ...]
gtr track --output commits.csv URL [URL ...]

gtr tag list --owner OWNER --repo REPO
gtr tag latest --owner OWNER --repo REPO
gtr tag get --owner OWNER --repo REPO TAG

gtr release list --owner OWNER --repo REPO
gtr release latest --owner OWNER --repo REPO
gtr release get --owner OWNER --repo REPO TAG

gtr download --owner OWNER --repo REPO --ext .tar.gz [--tag TAG]
gtr install [-k|--keep-source] [-s|--shortcut NAME:PATH ... | --no-shortcuts] PATH
gtr install -u|--untrusted -o|--owner OWNER -r|--repo REPO -t|--tag TAG \
  [-s|--shortcut NAME:PATH ... | --no-shortcuts] PATH
gtr install --venv PATH PATH_TO_WHEEL.whl
gtr install --pipx [--name NAME] PATH

gtr ensurepath
gtr config

Add `--yaml` for structured YAML output.
```

Downloads are saved under `APP_DIR/{owner}/{repo}/{tag}/{filename}`. If a tag contains `/`, only the directory name replaces `/` with `-`; API lookups still use the exact tag.

By default, `gtr install` only accepts paths inside that downloaded layout. Archives are extracted into the same `APP_DIR/{owner}/{repo}/{tag}` directory as the downloaded asset, and AppImage files are marked executable in place.

Python wheel assets (`.whl`) can be downloaded like other release assets and installed only into an explicit virtual environment root with `gtr install --venv PATH WHEEL.whl`. The virtual environment must contain `pyvenv.cfg`; GTR runs that environment's Python with `-m pip install` and deletes the wheel after a successful install unless `--keep-source` is used.

Use `gtr install --pipx PATH` for Python application archives or wheels that expose command-line entry points. GTR invokes `pipx` through the current Python environment, deletes the source after a successful install unless `--keep-source` is used, and passes `--name NAME` to pipx as a suffix when provided. With `--keep-source`, archive sources are also extracted into the repo/tag directory and pipx installs from that extracted directory.

Use `gtr install --untrusted --owner OWNER --repo REPO --tag TAG PATH` to install a local file outside `APP_DIR`. The provided owner/repo/tag context determines the destination under `APP_DIR`; slash-containing tags replace `/` with `-` only for the directory name.

Shortcut creation creates command links/wrappers in `APP_DIR/bin` and user-menu shortcuts for the current platform. Use repeatable `--shortcut NAME:PATH` to create exact shortcuts and skip auto-detection. If no shortcut option is provided, executable candidates are auto-detected and selected interactively when stdin is a TTY; use `--no-shortcuts` to skip shortcut creation entirely.

Use `gtr ensurepath` or `gtr.ensure_path()` to ensure `APP_DIR/bin` is available on `PATH`. On Linux and macOS, GTR detects the current shell and appends to the matching user shell file. On Windows, GTR updates the current user's PATH registry entry and falls back to the PowerShell profile if registry updates are unavailable.

## Configuration

User can save configuration values in `~/.config/gtr/conf.yaml`. `token` may be null; unauthenticated GitHub requests are still attempted when possible.

Use `gtr config` to open the effective configuration in the configured editor. The command writes the edited values back to the user config file and prints the updated path; add `--yaml` for structured metadata.

```yaml
APP_DIR: ~/Apps
github:
  token:
gitlab:
  token:
gitea:
  token:

punki:
  url: https://punki.dominus.local/owner/provider
  provider: gitea
```

Custom providers are arbitrary top-level entries with `url` and `provider` keys.

## Documentation

## License
