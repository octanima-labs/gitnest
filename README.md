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
from remotes import GitHub
import utils as ut


my_repo = GitHub(owner='owner', repo='repo')

remote = Remote.parse(url) # Deduce provider, owner, and repo from url. Return corresponding Github, Gitlab, Gitea instance

my_repo.get_releases()
my_repo.get_assets(tag_id)
asset = my_repo.download_asset(tag)
ut.install(asset)
```

### CLI usage

```text
gtr track -p|--provider PROVIDER URL [URL ...] -e|--export PATH 		Track those commits. The url must include the commit ID. The provider will be deduced from the url (github, gitlab, gitea, ...). The param `-e` (optional) allows to export results to file (excel format)

`-p` allows to force a specific provider (github, gitlab, gitea). If not provided, try to obtain from the url, else from `CONF.known_hosts` else raise an error.

gtr tags -p|--provider PROVIDER -u|--url URL --owner OWNER -r|--repo REPO
gtr assets -p|--provider PROVIDER -u|--url URL -t|--tag TAG_ID -o|--owner OWNER -r|--repo REPO

If `-u` provided, `owner` and `repo` will be deduced from the url using to the specific provider class (github, gitlab, gitea, ...). Else use fallback params (`-t`, `-o`, `-r`)

gtr install -p|--provider PROVIDER -u|--url URL -t|--tag TAG_ID -o|--owner OWNER -r|--repo REPO -e|--extension EXT

If `-u` provided, The provider will be deduced from the url (github, gitlab, gitea, ...). Else use fallback params (`-t`, `-o`, `-r`, `-e)

gtr conf

Opens with a terminal text editor the conf file (create it if dos not exist). The default config file has this structure (yaml):

github:
  token:
gitlab:
  token:
gitea:
  token:
custom_repos:
  extra:
    url: https://punki.dominus.local/owner/provider
    provider: gitea # github or gitlab, one of the declared providers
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