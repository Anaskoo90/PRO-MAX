"""
Token Abstractions: JWT access-token issuance/verification, PyJWT-backed.
Refresh tokens are intentionally opaque random strings looked up against
identity.sessions.refresh_token_hash (per the Physical Schema) rather than
JWTs — they're never parsed client-side, so there's no reason to pay JWT's
encoding overhead or expose their structure.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import jwt

from app.platform_core.shared_kernel.utils import utcnow


@dataclass(frozen=True, slots=True)
class TokenClaims:
    subject_user_id: UUID
    org_id: UUID
    scopes: tuple[str, ...]
    expires_at_epoch: int
    session_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class MfaChallengeClaims:
    subject_user_id: UUID
    org_id: UUID
    challenge_id: UUID
    expires_at_epoch: int
    # Fingerprint of the credential the first factor was checked against (see
    # AuthenticationService._credential_fingerprint): a challenge dies with that credential.
    credential_fingerprint: str


@dataclass(frozen=True, slots=True)
class OAuthStateClaims:
    org_id: UUID
    provider_key: str
    state_id: UUID
    expires_at_epoch: int
    binding_hash: str  # SHA-256 (hex) of the nonce held by the client that started the flow


class JwtTokenService:
    def __init__(self, *, signing_key: str, algorithm: str = "HS256") -> None:
        self._signing_key = signing_key
        self._algorithm = algorithm

    def issue_access_token(
        self,
        *,
        user_id: UUID,
        org_id: UUID,
        scopes: list[str],
        session_id: UUID | None = None,
        ttl: timedelta = timedelta(minutes=15),
    ) -> str:
        now = utcnow()
        payload: dict[str, Any] = {
            "sub": str(user_id),
            "org_id": str(org_id),
            "scopes": scopes,
            "token_use": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + ttl).timestamp()),
        }
        if session_id is not None:
            payload["sid"] = str(session_id)
        return jwt.encode(payload, self._signing_key, algorithm=self._algorithm)

    def verify(self, token: str) -> TokenClaims:
        payload = self._decode(token, expected_use="access")
        return TokenClaims(
            subject_user_id=UUID(payload["sub"]),
            org_id=UUID(payload["org_id"]),
            scopes=tuple(payload.get("scopes", [])),
            expires_at_epoch=payload["exp"],
            session_id=UUID(payload["sid"]) if payload.get("sid") else None,
        )

    def issue_mfa_challenge_token(
        self,
        *,
        user_id: UUID,
        org_id: UUID,
        credential_fingerprint: str,
        ttl: timedelta = timedelta(minutes=5),
    ) -> str:
        now = utcnow()
        payload: dict[str, Any] = {
            "sub": str(user_id),
            "org_id": str(org_id),
            "jti": str(UUID(bytes=secrets.token_bytes(16))),
            "cfp": credential_fingerprint,
            "token_use": "mfa_challenge",
            "iat": int(now.timestamp()),
            "exp": int((now + ttl).timestamp()),
        }
        return jwt.encode(payload, self._signing_key, algorithm=self._algorithm)

    def verify_mfa_challenge_token(self, token: str) -> MfaChallengeClaims:
        payload = self._decode(
            token,
            expected_use="mfa_challenge",
            additional_required_claims=("jti", "cfp"),
        )
        return MfaChallengeClaims(
            subject_user_id=UUID(payload["sub"]),
            org_id=UUID(payload["org_id"]),
            challenge_id=UUID(payload["jti"]),
            expires_at_epoch=payload["exp"],
            credential_fingerprint=str(payload["cfp"]),
        )

    def issue_oauth_state_token(
        self,
        *,
        org_id: UUID,
        provider_key: str,
        binding_hash: str,
        ttl: timedelta = timedelta(minutes=10),
    ) -> str:
        now = utcnow()
        payload: dict[str, Any] = {
            "sub": "oauth_authorization",
            "org_id": str(org_id),
            "provider": provider_key,
            "bnd": binding_hash,
            "jti": str(UUID(bytes=secrets.token_bytes(16))),
            "token_use": "oauth_state",
            "iat": int(now.timestamp()),
            "exp": int((now + ttl).timestamp()),
        }
        return jwt.encode(payload, self._signing_key, algorithm=self._algorithm)

    def derive_pkce_verifier(self, state_id: UUID) -> str:
        """RFC 7636 code_verifier for one OAuth flow, recomputed at the callback instead of
        stored: base64url(HMAC-SHA256(signing key, label + state id)), 43 characters. It never
        leaves the server; only its S256 challenge goes to the provider. Domain-separated from
        every JWT this key signs."""
        digest = hmac.new(
            self._signing_key.encode("utf-8"),
            b"guilddesk.oauth.pkce.v1:" + state_id.bytes,
            hashlib.sha256,
        ).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    @staticmethod
    def pkce_s256_challenge(verifier: str) -> str:
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    def verify_oauth_state_token(self, token: str) -> OAuthStateClaims:
        payload = self._decode(
            token,
            expected_use="oauth_state",
            additional_required_claims=("jti", "provider", "bnd"),
        )
        return OAuthStateClaims(
            org_id=UUID(payload["org_id"]),
            provider_key=str(payload["provider"]),
            state_id=UUID(payload["jti"]),
            expires_at_epoch=payload["exp"],
            binding_hash=str(payload["bnd"]),
        )

    def _decode(
        self,
        token: str,
        *,
        expected_use: str,
        additional_required_claims: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        # Every token this service verifies (access, MFA challenge, OAuth
        # state) arrives from an untrusted client, so oversized or malformed
        # input must end as a PyJWT error - which callers map to 401/422 -
        # never as an unexpected exception and an HTTP 500.
        if not isinstance(token, str) or len(token) > MAX_TOKEN_LENGTH:
            raise jwt.DecodeError("Token is malformed")
        try:
            payload = jwt.decode(
                token,
                self._signing_key,
                algorithms=[self._algorithm],
                options={
                    "require": [
                        "sub",
                        "org_id",
                        "exp",
                        "token_use",
                        *additional_required_claims,
                    ]
                },
            )
        except jwt.PyJWTError:
            raise
        except (RecursionError, ValueError, TypeError, KeyError, OverflowError) as exc:
            # e.g. a deeply nested JSON header raised RecursionError from
            # json.loads in PyJWT <= 2.13.0 (GHSA-8wjv-2p76-3863).
            raise jwt.DecodeError("Token is malformed") from exc
        if payload["token_use"] != expected_use:
            raise jwt.InvalidTokenError(f"Expected a {expected_use} token")
        return payload


# Upper bound on any token handed to JwtTokenService for verification. Real
# tokens are under 1 KiB (access tokens carry no scopes); 8 KiB leaves wide
# headroom and keeps hostile input far below the sizes that stress the
# JSON/base64 decoders.
MAX_TOKEN_LENGTH = 8192
