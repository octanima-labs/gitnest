# Integration suite

Runs the installed `gitnest` CLI against live GitHub and GitLab releases inside an Ubuntu container.

## Running

From `public/`:

```sh
GITHUB_TOKEN=$(gh auth token) tests/integration/run.sh [pytest args]
```

- Needs Docker; takes about 10 minutes and downloads about 200 MB.
- `-m "not slow"` skips the 50 MB Frida napi install.
- The image's entrypoint always passes `/tests/integration`, so extra path arguments do not narrow the run; use `-k`.
- `GITNEST_INTEGRATION_IMAGE` overrides the image name; `GITNEST_INTEGRATION_TTY=1` runs the container with `-it`.

## How it works

- `run.sh` pipes an explicit tar context to `docker build` (works without BuildKit) and runs `ubuntu:24.04` as user `tester`, with passwordless sudo and apt assume-yes. Every run starts from a fresh container.
- The token is passed with a value-less `-e GITHUB_TOKEN`, so it stays out of the process list.
- `tests/conftest.py` ignores this directory unless `GITNEST_INTEGRATION=1` (set by the image), and `conftest.py` here skips everything outside the container, because the suite writes to the real HOME and runs `sudo apt`.
- `conftest.GITHUB_TOKEN` is read once at import, since the root autouse fixture removes token variables from every test. gitnest subprocesses therefore authenticate through `conf.yaml` (`write_conf(token=False)` omits the token), and `gitnest(..., env={...})` passes variables explicitly.

## Writing tests

- Drive the CLI through subprocesses with stdin closed (non-interactive) and assert on `--yaml` output plus filesystem state.
- Tags are pinned in `conftest.py`; only explicit "latest" tests follow upstream.
- Lifecycle classes are `@pytest.mark.incremental` (a failed step xfails the rest). Each class uses its own repo/tag directory, because uninstall deletes the whole tag directory.
- Known gitnest bugs are `xfail(strict=True)` tests asserting the correct behavior; known design gaps assert the current behavior with a "flagged" comment. A fix removes the matching marker.
