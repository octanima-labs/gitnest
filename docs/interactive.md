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
table add the launchers, the verification (`verified (SOURCE)` with the recorded
SHA-256, `unverified` with it, or `unknown` for versions recorded before gitnest verified
files), path, and install ID. Warnings such as an interrupted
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

Both modes have a SHA-256 field (`--sha256`) and a Require digest toggle
(`--require-digest`), which starts as the `REQUIRE_DIGEST` setting. A malformed digest is
reported before the check.

Enter in a field (or Check) checks without downloading or changing anything, like
`--dry-run`: the release, channel, platform, every asset with its status and
reason, and the preference that decided. When several assets fit equally, pick one
with Enter in the list. The summary names the digest the file would be verified against
(`forge`, `checksum-file NAME`, or your SHA-256), or says it would be unverified; to find it
the check reads the release's checksum files into memory, also after you pick one of tied
assets, but never downloads the file or writes anything. When Require digest is on and no
digest exists, Download, Install, and Update are not offered and the panel says why
(Switch still is). A local file is hashed during the check; a wrong SHA-256 fails the check
with both digests and keeps the file. Editing anything clears the result until the next check.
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
Results (including `Verified FILE (SOURCE)` or that the file is unverified) and failures
(a digest mismatch with both digests, or the kept download and the retry command) appear
in the panel, and the app list then selects the app. Confirm install passes the verified
digest, as the printed confirm command does.

The interface needs stdin and stdout on a terminal, works in 80×24, and honors
`NO_COLOR`. Without a terminal, or with `--yaml`, `gitnest` without a command stays
a usage error (exit status 2), so scripts and programs keep using the commands.
