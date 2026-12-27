# API reference

This reference is generated from the docstrings in `src/gitnest`, which are the source of
truth; build it with `hatch -e docs run build`. Everything listed under `gitnest.utils`,
`gitnest.remotes`, and `gitnest.platforms` that the package re-exports can be imported
from `gitnest` directly (`from gitnest import install_from_url`). See
[Library usage](library.md) for a guided tour.

The command-line `--yaml` output is a separate, versioned contract: see
[YAML output](yaml-output.md).

## gitnest

```{eval-rst}
.. automodule:: gitnest
   :no-members:

.. autodata:: gitnest.YAML_SCHEMA
   :no-value:
```

## gitnest.utils: app management

```{eval-rst}
.. automodule:: gitnest.utils
```

## gitnest.remotes: providers, targets, and downloads

```{eval-rst}
.. automodule:: gitnest.remotes
```

## gitnest.digests: SHA-256 verification

```{eval-rst}
.. automodule:: gitnest.digests
```

## gitnest.platforms: platform detection and asset selection

```{eval-rst}
.. automodule:: gitnest.platforms
```

## gitnest.config: configuration

```{eval-rst}
.. automodule:: gitnest.config
   :exclude-members: CONF

.. autodata:: gitnest.config.CONF
   :no-value:
```

## gitnest.ui: terminal output and front-end hooks

```{eval-rst}
.. automodule:: gitnest.ui
```
