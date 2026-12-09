# Library usage

Everything the CLI does is available from Python: `import gitnest`. Library calls never
prompt and never print; they raise exceptions (usually `ValueError` with an actionable
message) before changing anything when a decision is missing. Every function and result
type is described in the [API reference](api.md).

```python
from gitnest import Github, Platform, Remote, ensure_path, install, install_from_url, list_apps, switch, uninstall, update
from gitnest.remotes import remote_for

my_repo = Github(owner='owner', repo='repo')  # github.com
corp_repo = remote_for('corp', 'owner', 'repo')  # a configured GitHub Enterprise provider

remote = Remote.parse_url(url) # Deduce provider instance, owner, and repo.

my_repo.list_releases()
my_repo.list_tags()
download = my_repo.download_asset()  # latest release, asset for this machine
download = my_repo.download_asset(tag='v1.0.0', ext='.tar.gz', filters=['musl'])
download = my_repo.download_asset(platform=Platform('macos', 'arm64'))
install(download)
update(download)  # installs beside the old version and makes it active
switch('repo', 'v1.0.0')  # roll back: the launchers run v1.0.0 again
uninstall('repo', yes=True)  # every installed version
install_from_url('github/owner/repo')  # download + install in one step (URLs work too)
install_from_url('github/BurntSushi/ripgrep', links=[('rg', None)])  # launcher rg runs rg or rg.exe
install(download, links=[('tool', 'bin/tool'), ('helper', None)])  # LinkSpec: (name, path or None)
Remote.parse_target('github/owner/repo/v1.0.0/.tar.gz')  # release target -> provider, repo, tag, selector
list_apps()
ensure_path()
```

The `links` argument of `install`, `install_from_url`, `update`, and `switch` takes
`gitnest.LinkSpec` pairs, `tuple[str, str | None]`: `(name, path)` runs `path` inside the
installed version, like `--link NAME:PATH`, and `(name, None)` picks the executable named
`name` (ignoring case, `.AppImage`, and suffixes such as `.exe`), else the only one, like
`--link NAME` (see [Launchers named without a path](installing.md#launchers-named-without-a-path)).
When neither picks exactly one, the call raises `ValueError` listing the executables
before any launcher is created.

The `icon` argument of the same four functions is `--icon`: the image the Linux
user-menu shortcuts show instead of the detected one, a path relative to the installed
version or an absolute (or `~`) path that is copied into it. A wrong type or a missing
file raises `ValueError` before any launcher is created, and so does `icon` with
`no_links=True`; on Windows and macOS it is ignored with a note. The results report the
icon in `InstallInfo.icon_path`/`icon_source` and `SwitchInfo.icon_path`/`icon_source`
(see [Shortcut icons](installing.md#shortcut-icons)):

```python
install(download, links=[('tool', 'bin/tool')], icon='share/pixmaps/tool.svg')
switch('repo', 'v1.0.0', icon='~/Pictures/tool.png')  # also for the active version
```

Handoffs and failures are part of the results. `install_from_url` returns a
`DownloadInstallInfo` whose `handoff` (a `HandoffInfo`) is set, and nothing recorded, when
the selected file is a `.deb`/`.rpm` or a Windows installer: `handoff.kind` is
`system_package` or `windows_installer`. gitnest never runs either; run the step yourself
(for an installer, `handoff.installer_command` or the installer with your own arguments)
and then record it with `confirm_system_package` or `confirm_windows_installer`. A pip or
pipx run that fails raises `InstallFailedError` (a `RuntimeError` whose `info` is the
failed attempt's `InstallInfo`), records nothing, and keeps the source:

```python
from gitnest import InstallFailedError, confirm_windows_installer, install_from_url

result = install_from_url('github/laurent22/joplin/*Setup*.exe')
if result.handoff is not None and result.handoff.kind == 'windows_installer':
    run_my_installer(result.download.path, '/S')            # silent switches you know for this app
    confirm_windows_installer(result.download.path, program='joplin',
                              origin=result.download.source_url)  # Windows only; verified: True
try:
    install_from_url('github/owner/tool/.whl', pipx=True)
except InstallFailedError as error:
    print(error, error.info.exit_code)  # the pipx command, its exit code, and the kept source
```

Library calls print nothing and show no progress. gitnest reports its steps through
the standard `logging` module under the `gitnest` logger (a `NullHandler` keeps it
silent by default); configure logging to see them.

Front ends that own the terminal use these hooks, so gitnest never reads stdin or
writes to the terminal under them:

```python
from gitnest import check_install_source, install, install_from_url, resolve_install_url, resolution_names, ui
from gitnest.remotes import parse_from_target

def choose(destination, executables, repo):  # instead of the terminal question
    return [(repo, executables[0])]          # (launcher name, executable) pairs; [] for none

with ui.use_reporter(my_reporter):  # progress(), spinner(), process_output(): see gitnest.ui.Reporter
    plan = resolve_install_url('github/owner/repo')               # what would be installed
    install_from_url('github/owner/repo', choose_links=choose,
                     expect_asset=resolution_names(plan)[0])      # exactly that, or ValueError
    source = check_install_source('tool.AppImage', untrusted=True,
                                  **dict(zip(('provider', 'owner', 'repo', 'tag'),
                                             parse_from_target('direct/acme/tool/1.2'))))
    install(source.path, untrusted=True, provider=source.provider, owner=source.owner,
            repo=source.repo, tag=source.tag, choose_links=choose)
```

A cancellable download raises `gitnest.ui.Cancelled` once the reporter's progress
handle reports `cancelled`; no partial file is left and nothing is recorded.
