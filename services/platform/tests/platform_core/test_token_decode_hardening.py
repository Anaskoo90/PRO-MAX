"""JWT decoding hardening and cross-version compatibility (P0-2, PyJWT 2.15.1).

* Malformed or oversized tokens of every type end as PyJWT errors, never as
  an unexpected exception (a 200,000-level nested JSON header raised
  RecursionError in PyJWT 2.13.0: GHSA-8wjv-2p76-3863).
* A signature padded with non-Base64URL characters is rejected
  (GHSA-hxm8-2xgr-2p9m: 2.13.0 accepted ``<token>!!!!``).
* Golden vectors recorded with PyJWT 2.13.0 and cryptography 49.0.0 prove
  that tokens and encrypted fields stay valid across the upgrade in both
  directions, so a rolling deploy or a rollback is safe.
"""

from __future__ import annotations

import base64
import time
import uuid

import jwt
import pytest
from app.platform_core.security.encryption import FieldEncryptionService
from app.platform_core.security.token import MAX_TOKEN_LENGTH, JwtTokenService

SIGNING_KEY = "golden-vector-signing-key-not-a-secret-0000000000"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.fixture
def service() -> JwtTokenService:
    return JwtTokenService(signing_key=SIGNING_KEY)


def _verifiers(service: JwtTokenService):
    return {
        "access": service.verify,
        "mfa_challenge": service.verify_mfa_challenge_token,
        "oauth_state": service.verify_oauth_state_token,
    }


def _valid_tokens(service: JwtTokenService) -> dict[str, str]:
    """Signed directly with the service's key rather than through the
    issue_* methods, so these tests do not depend on their parameters. Each
    payload carries every claim that any current token format requires,
    including the credential-fingerprint ("cfp") and browser-binding ("bnd")
    claims, which older formats simply ignore."""
    now = int(time.time())
    common = {"org_id": str(uuid.uuid4()), "iat": now, "exp": now + 300}
    payloads = {
        "access": {
            "sub": str(uuid.uuid4()),
            "scopes": [],
            "token_use": "access",
            "sid": str(uuid.uuid4()),
        },
        "mfa_challenge": {
            "sub": str(uuid.uuid4()),
            "jti": str(uuid.uuid4()),
            "cfp": "0" * 64,
            "token_use": "mfa_challenge",
        },
        "oauth_state": {
            "sub": "oauth_authorization",
            "provider": "discord",
            "jti": str(uuid.uuid4()),
            "bnd": "0" * 64,
            "token_use": "oauth_state",
        },
    }
    return {
        name: jwt.encode({**payload, **common}, SIGNING_KEY, algorithm="HS256")
        for name, payload in payloads.items()
    }


@pytest.mark.parametrize("token_type", ["access", "mfa_challenge", "oauth_state"])
def test_deeply_nested_header_is_a_decode_error(service: JwtTokenService, token_type: str) -> None:
    nested = _b64url(b"[" * 200_000) + "." + _b64url(b"{}") + ".AAAA"
    with pytest.raises(jwt.DecodeError):
        _verifiers(service)[token_type](nested)


@pytest.mark.parametrize("token_type", ["access", "mfa_challenge", "oauth_state"])
def test_oversized_tokens_are_refused_before_parsing(
    service: JwtTokenService, token_type: str
) -> None:
    oversized = _b64url(b'{"alg":"HS256"}') + "." + "A" * MAX_TOKEN_LENGTH + ".AAAA"
    with pytest.raises(jwt.DecodeError):
        _verifiers(service)[token_type](oversized)


def test_length_cap_has_wide_headroom_over_real_tokens(service: JwtTokenService) -> None:
    for token in _valid_tokens(service).values():
        assert len(token) * 8 < MAX_TOKEN_LENGTH


@pytest.mark.parametrize("token_type", ["access", "mfa_challenge", "oauth_state"])
@pytest.mark.parametrize("suffix", ["!!!!", "====", "*", " ", "é"])
def test_signature_with_characters_outside_base64url_is_rejected(
    service: JwtTokenService, token_type: str, suffix: str
) -> None:
    token = _valid_tokens(service)[token_type]
    _verifiers(service)[token_type](token)  # the untouched token is valid
    with pytest.raises(jwt.InvalidTokenError):
        _verifiers(service)[token_type](token + suffix)


@pytest.mark.parametrize("token_type", ["access", "mfa_challenge", "oauth_state"])
@pytest.mark.parametrize(
    "garbage",
    [
        "",
        "a",
        "a.b",
        "a.b.c.d",
        "..",
        "\x00.\x00.\x00",
        _b64url(b"\xff\xfe") + "." + _b64url(b"{}") + ".AAAA",  # header not UTF-8
        _b64url(b"[]") + "." + _b64url(b"{}") + ".AAAA",  # header not an object
        _b64url(b'{"alg":"none"}') + "." + _b64url(b'{"sub":"x"}') + ".",
        _b64url(b'{"alg":"HS256"}') + "." + _b64url(b"[1e999999]") + ".AAAA",
    ],
)
def test_malformed_tokens_only_raise_pyjwt_errors(
    service: JwtTokenService, token_type: str, garbage: str
) -> None:
    with pytest.raises(jwt.PyJWTError):
        _verifiers(service)[token_type](garbage)


# --- golden vectors recorded with PyJWT 2.13.0 / cryptography 49.0.0 ----------

GOLDEN_PAYLOADS = {
    "access": {
        "sub": "0190c3a0-0000-7000-8000-000000000001",
        "org_id": "0190c3a0-0000-7000-8000-000000000002",
        "scopes": [],
        "token_use": "access",
        "iat": 1765000000,
        "exp": 4102444800,
        "sid": "0190c3a0-0000-7000-8000-000000000003",
    },
    "mfa_challenge": {
        "sub": "0190c3a0-0000-7000-8000-000000000001",
        "org_id": "0190c3a0-0000-7000-8000-000000000002",
        "token_use": "mfa_challenge",
        "jti": "0190c3a0-0000-7000-8000-000000000004",
        "cfp": "0000000000000000000000000000000000000000000000000000000000000000",
        "iat": 1765000000,
        "exp": 4102444800,
    },
}
# HS256 is deterministic: the same header, payload and key give the same
# signature. These are the signatures PyJWT 2.13.0 produced.
PYJWT_2_13_SIGNATURES = {
    "access": "t6bU5gJXNNwPVSi-EXDvbyztX_PyZJLvy4-pP0DyhFc",
    "mfa_challenge": "cGo9MwPeE70mo23WYGX1eORLY7GqrOzAFWhFj9qVFJQ",
}


@pytest.mark.parametrize("token_type", ["access", "mfa_challenge"])
def test_tokens_are_byte_identical_to_pyjwt_2_13(service: JwtTokenService, token_type: str) -> None:
    """Identical bytes mean tokens issued before the upgrade verify after it
    and tokens issued after it verify on a rolled-back deployment."""
    token = jwt.encode(GOLDEN_PAYLOADS[token_type], SIGNING_KEY, algorithm="HS256")
    assert token.rsplit(".", 1)[1] == PYJWT_2_13_SIGNATURES[token_type]
    _verifiers(service)[token_type](token)


FERNET_TEST_KEY = base64.urlsafe_b64encode(b"golden-vector-key-not-secret-32b")
CIPHERTEXT_FROM_CRYPTOGRAPHY_49 = (
    "gAAAAABrGO8thbMcFbWeYtcrZwHuTjgkJB6FMGSGSeo83wuCQltYZKkPVWk7C2fD2vwrbMgsQBlbUw6dLi_OVCwI0kXSki_"
    "sDWG1mVK2EJ2WfowWi8ry_kjIUxIBN8VDuLBbq0GJNP9Z"
)


def test_fields_encrypted_by_cryptography_49_still_decrypt() -> None:
    plaintext = FieldEncryptionService(FERNET_TEST_KEY).decrypt(CIPHERTEXT_FROM_CRYPTOGRAPHY_49)
    assert plaintext == "field value encrypted by cryptography 49.0.0"


def test_fernet_round_trip_and_format_are_unchanged() -> None:
    service = FieldEncryptionService(FERNET_TEST_KEY)
    ciphertext = service.encrypt("round trip")
    assert ciphertext.startswith("gAAAAA")  # Fernet version byte 0x80, readable by older releases
    assert service.decrypt(ciphertext) == "round trip"


def test_expired_tokens_are_still_rejected(service: JwtTokenService) -> None:
    payload = {**GOLDEN_PAYLOADS["access"], "iat": 1_000_000_000, "exp": 1_000_000_300}
    with pytest.raises(jwt.ExpiredSignatureError):
        service.verify(jwt.encode(payload, SIGNING_KEY, algorithm="HS256"))
