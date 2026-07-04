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
from gtr import Github, Remote, install


my_repo = Github(owner='owner', repo='repo')

remote = Remote.parse_url(url) # Deduce provider, owner, and repo.

my_repo.list_releases()
my_repo.list_tags()
download = my_repo.download_asset(tag=None, ext='.tar.gz')
install(download)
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
gtr install [--keep-archive] PATH

Add `--yaml` for structured YAML output.
```

## Configuration

User can save some configuration values in a runtime configuration file. `token` may be null, if a certain provider API requires a token let the API call fail clearly; but sometimes no token is required, so do always try to do the requests even if no token is configured.

```yaml
github:
  token:
gitlab:
  token:
gitea:
  token:
```

## Documentation

## License
