# Installation

gitnest needs Python 3.11 or newer and runs on Linux, macOS, and Windows.

## Install the command

Install it as an isolated app with [pipx](https://pipx.pypa.io/) (or `uv tool install gitnest`):

```sh
pipx install gitnest
gitnest --version
```

This installs the `gitnest` command. For [library use](library.md), install the
`gitnest` package into your project's environment instead (`pip install gitnest`) and
`import gitnest`.

## Put launchers on PATH

gitnest creates launchers for installed apps in the launcher directory, `~/.local/bin`
by default (`%USERPROFILE%\.local\bin` on Windows), the same directory pipx and uv use.
Many Linux distributions already have it on `PATH`; macOS and Windows usually do not.
Add it once, then open a new shell:

```sh
gitnest ensurepath
```

To use another directory, set `BIN_DIR` in the [configuration](configuration.md).

## First steps

```sh
gitnest install -D github/sharkdp/fd   # download fd for this machine, ask for launcher names
fd --version
gitnest list --installed
gitnest                                # browse apps in the interactive interface
```

Without a token, github.com allows 60 API requests per hour. Set `github.token` with
`gitnest config` to raise the limit and to reach private repositories; see
[Tokens](configuration.md#tokens).

## Upgrade

```sh
pipx upgrade gitnest
```

Breaking changes, including changes to the [YAML schema](yaml-output.md), are listed in the
[changelog](https://github.com/octanima-labs/gitnest/blob/main/CHANGELOG.md).

## Remove gitnest

Apps installed by gitnest stay installed after gitnest itself is removed. Uninstall them
first if you want them gone (`gitnest uninstall NAME -y` for each app in
`gitnest list --installed`), then:

```sh
pipx uninstall gitnest
```

The app directory `~/.gitnest` and the configuration file (`~/.config/gitnest/conf.yaml`
on Linux) are left in place; delete them by hand when they are no longer needed.
