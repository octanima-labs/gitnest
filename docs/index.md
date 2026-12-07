# gitnest

*Grab the release. Give it a home.*

gitnest installs apps from GitHub and GitLab releases. It picks the release asset that
fits your machine, installs it under `~/.gitnest` with launchers on your `PATH`, keeps
several versions side by side, and lets you switch, update, or uninstall them later.
It works with github.com, gitlab.com, GitHub Enterprise, and self-managed GitLab, as a
CLI, an interactive terminal interface, a Python library, and a YAML API for scripts.

```sh
pipx install gitnest
gitnest install -D github/sharkdp/fd/v10.1.0   # a specific release, asset for this machine
gitnest install --update -D github/sharkdp/fd  # newest stable release, installed beside it
gitnest switch fd v10.1.0                      # roll back: the launchers run v10.1.0 again
```

## Guides

- [Installation](installation.md): install gitnest and put its launchers on `PATH`.
- [CLI usage](cli.md): commands, release targets in a nutshell, output and verbosity.
- [Interactive interface](interactive.md): browse, switch, uninstall, and install from a terminal UI.
- [Downloads and asset selection](downloads.md): release targets, GitLab, how gitnest
  picks the asset, and release channels.
- [Installing and managing apps](installing.md): one-step installs, system packages,
  installed versions, updates, uninstall, cleaning, and launchers.
- [Configuration](configuration.md): `APP_DIR`, launcher directory, asset preferences,
  custom providers, and tokens.
- [Troubleshooting](troubleshooting.md): common problems, errors, and exit codes.

## Reference

- [YAML output](yaml-output.md): the stable `--yaml` schema for programs.
- [Library usage](library.md): calling gitnest from Python.
- [API reference](api.md): generated from the docstrings in `src/gitnest`.
- [Changelog](https://github.com/octanima-labs/gitnest/blob/main/CHANGELOG.md)

```{toctree}
:hidden:
:caption: Guides

installation
cli
interactive
downloads
installing
configuration
troubleshooting
```

```{toctree}
:hidden:
:caption: Reference

yaml-output
library
api
```
