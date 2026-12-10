"""Whether the interactive API documentation is served.

/docs, /redoc and /openapi.json describe every route, parameter and schema. They are on by
default in local/development/test and off in staging/production (settings.api_docs_enabled
overrides either way).
"""

from __future__ import annotations

from typing import Any

from app.platform_core.configuration.settings import PlatformSettings


def api_documentation_options(settings: PlatformSettings) -> dict[str, Any]:
    """Keyword arguments for FastAPI(): empty (FastAPI's defaults) when the docs are on,
    every documentation URL switched off otherwise."""
    if settings.api_docs_are_enabled:
        return {}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}
