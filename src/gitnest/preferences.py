"""Load per-OS asset preferences from the gitnest configuration."""

from __future__ import annotations

from typing import Any

from .config import CONF
from .platforms import OS_VALUES, AssetPreferences

PREFERENCE_KEYS = ("preferred_extensions", "preferred_variants")

# Invalid configuration is reported as ValueError throughout gitnest, including wrong
# value types (hence the TRY004 suppressions below).


def _strings(value: Any, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError(f"{key} must be a list of non-empty strings")
    return tuple(value)


def load_preferences(os_name: str, conf: Any = None) -> AssetPreferences:
    """Return the configured :class:`AssetPreferences` for ``os_name``.

    Reads the ``assets`` section of ``conf`` (default: the gitnest configuration).
    Keys under ``assets`` must be ``linux``, ``windows``, or ``macos``, and each
    OS section may only contain ``preferred_extensions`` and ``preferred_variants``
    lists of strings.

    :raises ValueError: naming the offending ``assets.<key>`` when the section is invalid.
    """
    # Confease merges the user mapping over the defaults key by key, but a user list replaces the
    # default list, and unknown user keys stay in the result, so they are validated here.
    section = (conf if conf is not None else CONF).get("assets")
    if section is None:
        return AssetPreferences()
    if not isinstance(section, dict):
        raise ValueError(f"assets must be a mapping with keys: {', '.join(OS_VALUES)}")  # noqa: TRY004
    for os_key, os_section in section.items():
        if os_key not in OS_VALUES:
            raise ValueError(f"Unknown config section: assets.{os_key}. Accepted keys under assets: {', '.join(OS_VALUES)}")
        if os_section is None:
            continue
        if not isinstance(os_section, dict):
            raise ValueError(f"assets.{os_key} must be a mapping with keys: {', '.join(PREFERENCE_KEYS)}")  # noqa: TRY004
        for key, value in os_section.items():
            if key not in PREFERENCE_KEYS:
                raise ValueError(
                    f"Unknown config key: assets.{os_key}.{key}. Accepted keys: {', '.join(PREFERENCE_KEYS)}"
                )
            _strings(value, f"assets.{os_key}.{key}")

    os_section = section.get(os_name) or {}
    return AssetPreferences(
        extensions=_strings(os_section.get("preferred_extensions"), f"assets.{os_name}.preferred_extensions"),
        variants=_strings(os_section.get("preferred_variants"), f"assets.{os_name}.preferred_variants"),
    )
