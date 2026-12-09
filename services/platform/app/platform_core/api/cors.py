"""
Browser origins allowed to call this API.

One list feeds both browser-facing protections so they can never disagree:

* CORS (``cors_middleware_options``) - which pages may send cross-origin
  requests, including the OPTIONS preflight of every non-GET JSON request;
* cookie mode (identity/presentation/browser_session.py) - which page
  origins may use the HttpOnly refresh cookie.

The list is exactly ``cors_allowed_origins``: explicit origins, never "*".
In local, development and test environments only, an HTTP(S) loopback
origin is also allowed under its other loopback names with the same scheme
and port. Browsers treat ``http://localhost:5173``, ``http://127.0.0.1:5173``
and ``http://[::1]:5173`` as three different origins although they are the
same page on the same machine; a developer opening the "wrong" one had
every preflight refused ("Disallowed CORS origin"), so login and every
account change silently never left the browser. Staging and production get
no aliases.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from app.platform_core.configuration.profiles import EnvironmentProfile

_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
_LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})


def normalize_origin(url: str) -> str:
    """``scheme://host[:port]`` in lower case, without path or trailing slash."""
    parts = urlsplit(url.strip())
    return f"{parts.scheme}://{parts.netloc}".lower()


def _loopback_aliases(origin: str) -> list[str]:
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https") or parts.hostname not in _LOOPBACK_HOSTNAMES:
        return []
    port = f":{parts.port}" if parts.port is not None else ""
    return [f"{parts.scheme}://{host}{port}" for host in _LOOPBACK_HOSTS]


def browser_origins(
    *, configured: Iterable[str], environment: EnvironmentProfile
) -> tuple[str, ...]:
    origins: list[str] = []
    for raw in configured:
        origin = normalize_origin(raw)
        candidates = [origin]
        if not environment.is_production_like:
            candidates += _loopback_aliases(origin)
        for candidate in candidates:
            if candidate not in origins:
                origins.append(candidate)
    return tuple(origins)


def cors_middleware_options(
    *, configured: Iterable[str], environment: EnvironmentProfile
) -> dict[str, Any] | None:
    """Keyword arguments for Starlette's CORSMiddleware, or None when no
    browser origin is configured (then no cross-origin request is allowed)."""
    origins = browser_origins(configured=configured, environment=environment)
    if not origins:
        return None
    return {
        "allow_origins": list(origins),
        # Credentials: the browser must send/receive the HttpOnly refresh cookie on the
        # authentication endpoints (cookie mode, see identity/presentation/browser_session.py).
        # Safe only with an explicit origin list - which this is, never "*".
        "allow_credentials": True,
        "allow_methods": ["*"],
        "allow_headers": ["*"],
    }
