"""Parsing identifiers taken from URL paths.

A malformed identifier answers exactly like an unknown one (404 NOT_FOUND), so a caller learns
nothing from the difference and the server never logs a ValueError as an unexpected 500.
"""

from __future__ import annotations

from uuid import UUID

from app.platform_core.errors.api_exceptions import NotFoundError


def path_uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise NotFoundError("Resource not found") from None
