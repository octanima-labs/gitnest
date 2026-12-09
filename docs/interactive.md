# Interactive interface

Run `gitnest` without a command in a terminal to open the interactive interface:

```sh
gitnest
```

It lists the apps in `APP_DIR`, installed or downloaded only, grouped by provider
and owner as `gitnest list` groups them. For the selected app it shows every version,
newest installed first and then downloaded-only versions, with its state
(`● active`, `○ installed`, `↓ downloaded`, or `✗ missing` when the install
directory is gone), kind, release channel, and origin; the details below the
table add the launchers, path, and install ID. Warnings such as an interrupted
switch appear on top with the `gitnest switch` command that completes it.

| Key | Action |
| --- | --- |
| ↑ ↓, Tab | Move in the app tree or version table; Tab changes pane |
| Enter or `s` | Switch to the selected version (`gitnest switch`) |
| `u` | Uninstall the selected version (`gitnest uninstall NAME --id ID`) |
| `U` | Uninstall the app, every installed version (`gitnest uninstall NAME -y`) |
| `x` | Delete the selected downloaded-only version (`gitnest clean NAME --tag TAG -y`) |
| `c` | Clean the app's unused downloads (`gitnest clean NAME -y`) |
| `i` | Open the install panel, prefilled with the selected app |
| `/` | Filter apps by any part of `PROVIDER/OWNER/REPO`; Escape clears it |
| `r` | Refresh from `APP_DIR` |
| `?` | Show every key |
| `q` | Quit |

Every action follows the rules of the matching command and reports the same
result. Uninstalling and deleting ask for confirmation first, listing the
versions or the paths and sizes they remove. Switching when no version is active
asks which executables get launchers and their names. A system package version
shows its remove-and-confirm command, which you can copy (through the terminal
clipboard, OSC 52) and run in a shell, and a confirm action that checks the
package is gone. Operations run in the background: the interface stays
responsive, shows the running operation, and starts no other until it ends.
gitnest's messages appear in the Messages pane; failures show the error and its
notes and leave the interface open.

## Install panel

`i` opens the install panel. It has two modes:

- **Release target**: a target or URL, as `gitnest install -D` takes, with options for
  pre-releases, asset kind (`--ext`), asset-name filters (`--asset-name`, space
  separated, `^` excludes), pipx and its suffix, keeping the source, and ignoring
  the platform. A `direct/...` target switches to local file mode, since direct
  apps are downloaded manually.
- **Local file**: a file path, the release it belongs to (`PROVIDER/OWNER/REPO/TAG`,
  as `--untrusted --from`; empty for files inside `APP_DIR`), and an optional
  origin (`--origin`).

Enter in a field (or Check) checks without downloading or changing anything, like
`--dry-run`: the release, channel, platform, every asset with its status and
reason, and the preference that decided. When several assets fit equally, pick one
with Enter in the list. Editing anything clears the result until the next check.
The check then offers only what fits:

| Situation | Actions |
| --- | --- |
| The app is not installed | Download, Install |
| Other versions are installed | Download, Update (install beside and make it active), Install side by side (inactive); pipx and system packages offer Update only |
| The checked tag is installed but inactive | Download, Switch |
| The checked tag is installed and active | a notice, no action |
| Nothing fits | the reasons, no action |

Actions install exactly the checked asset; if the release changed since the check
(for example a new latest release), gitnest refuses before downloading and asks for a
new check. A new install asks which executables get launchers, as the CLI does;
choosing none installs without launchers. Downloads show size and speed and can be
cancelled with Escape or Cancel, leaving no partial file and no record; extraction
and running processes are shown but cannot be cancelled. The output of pip and pipx
goes to the Messages pane. A `.deb`, an `.rpm`, or a Windows installer is downloaded
and the panel shows the install-and-confirm command, with Copy and Confirm install
(which records the package once the package manager installed it, or the installer once
you ran it, as not verified); gitnest never runs `sudo` or installers.
Results and failures (with the kept download and the retry command) appear in the
panel, and the app list then selects the app.

The interface needs stdin and stdout on a terminal, works in 80×24, and honors
`NO_COLOR`. Without a terminal, or with `--yaml`, `gitnest` without a command stays
a usage error (exit status 2), so scripts and programs keep using the commands.
