"""Hostile tokens at the HTTP boundary (P0-2, GHSA-8wjv-2p76-3863).

With PyJWT 2.13.0 a single unauthenticated request whose MFA challenge token
had a 200,000-level nested JSON header raised RecursionError inside
jwt.decode, and /api/v1/auth/mfa/verify answered HTTP 500. Every hostile
token must instead get the endpoint's normal refusal (422 for MFA verify,
401 for bearer authentication). No database, broker or lifespan is needed:
all of these are refused before any persistence is touched."""

from __future__ import annotations

import base64

import pytest
from app.main import app
from fastapi.testclient import TestClient

client = TestClient(app, raise_server_exceptions=False)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


NESTED_HEADER_TOKEN = _b64url(b"[" * 200_000) + "." + _b64url(b"{}") + ".AAAA"
OVERSIZED_TOKEN = _b64url(b'{"alg":"HS256","typ":"JWT"}') + "." + "A" * 20_000 + ".AAAA"
MALFORMED_TOKENS = ["", "x", "a.b.c", _b64url(b"[]") + "." + _b64url(b"{}") + ".AAAA"]


@pytest.mark.parametrize("token", [NESTED_HEADER_TOKEN, OVERSIZED_TOKEN, *MALFORMED_TOKENS])
def test_mfa_verify_refuses_hostile_challenge_tokens_with_422(token: str) -> None:
    response = client.post(
        "/api/v1/auth/mfa/verify", json={"challenge_token": token, "code": "000000"}
    )
    assert response.status_code == 422, response.text[:200]


def test_bearer_authentication_refuses_a_nested_header_token_with_401() -> None:
    # Within common header-size limits, but deep enough to matter if the
    # length cap were removed: refused as an invalid token, not a 500.
    token = _b64url(b"[" * 6_000) + "." + _b64url(b"{}") + ".AAAA"
    response = client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401, response.text[:200]
