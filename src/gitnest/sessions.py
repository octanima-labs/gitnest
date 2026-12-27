"""HTTP sessions shared per provider instance; they carry no credentials (see :class:`gitnest.remotes.InstanceToken`).

Sessions also carry no ``Accept`` header: API queries and file downloads of one instance need
different ones, so each request passes its own.
"""

from __future__ import annotations

import requests


_SESSIONS: dict[str, requests.Session] = {}


def get_provider_session(provider: str) -> requests.Session:
    """Return the shared HTTP session for a provider name."""
    if provider not in _SESSIONS:
        _SESSIONS[provider] = requests.Session()
    return _SESSIONS[provider]


def clear_provider_sessions() -> None:
    """Reset shared sessions for tests or explicit reconfiguration."""
    for session in _SESSIONS.values():
        session.close()
    _SESSIONS.clear()
