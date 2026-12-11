"""Strength rules for secrets in staging/production (PR 1, finding S1).

Why this exists
---------------
The repository is public. Every secret-shaped value in it - CI workflow values, test
fixtures, ``.env.example`` placeholders, Compose defaults - is known to anyone. A deny-list
of a few placeholders missed the CI values, so a production deployment could start with a
JWT signing key printed in ``.github/workflows/backend-ci.yml``.

Two independent rules, applied only in staging/production:

1. **Publicly known values are refused**, for every secret setting. Values are compared by
   the SHA-256 of their text (exact, and with surrounding whitespace removed), so this module
   holds fingerprints only and never re-introduces a value. The list covers every value the
   repository publishes for a secret setting; ``tests/platform_core/test_secret_strength.py``
   fails if a new one appears without being listed here.
2. **Secrets this service generates itself** (JWT signing key, token pepper, bot service
   secret) must also look random: at least 32 characters, at least 10 distinct characters,
   no run of 8 identical characters, not one short unit repeated, and none of the words
   people type into placeholders. Third-party credentials (API keys, SMTP and S3
   credentials, Discord tokens) have formats set by their issuer, so only rule 1 applies.

A randomly generated secret fails rule 2 only by bad luck. Measured over 200,000 draws
each: ``secrets.token_urlsafe(32)`` (like ``openssl rand -base64 32``) about once in 7,000
(a marker word); 64-character hex (``openssl rand -hex 32``) never, since hex cannot spell
any marker; 32-character hex about once in 10,000 (too few distinct characters). The
message then says to generate a new value, which is always safe.

Messages name the setting and the problem, never the value or its fingerprint.

This file is standard-library only. An identical copy lives at
``discord_bot/utils/secret_strength.py`` (the bot image does not contain the platform);
a test keeps the two byte-identical.
"""

from __future__ import annotations

import hashlib
import re

MIN_GENERATED_SECRET_LENGTH = 32
MIN_DISTINCT_CHARACTERS = 10
MIN_DISTINCT_KEY_BYTES = 20

# Words that appear in placeholders and hand-written values, never (in practice) in output
# of a random generator. Compared case-insensitively against the whole value.
_PLACEHOLDER_MARKERS = (
    "change",
    "replace",
    "example",
    "placeholder",
    "dummy",
    "sample",
    "default",
    "secret",
    "password",
    "passwd",
    "token",
    "pepper",
    "signing",
    "insecure",
    "unsafe",
    "test",
    "local",
    "develop",
    "staging",
    "production",
    "guilddesk",
    "compose",
    "fixture",
    "ci-only",
    "your-",
    "fake",
    "mock",
    "demo",
)

_REPEATED_CHARACTER = re.compile(r"(.)\1{7,}", re.DOTALL)

# SHA-256 (hex) of every secret value published in this repository, generated from the
# repository itself (see the module docstring). Values, never listed here: CI workflow
# secrets, .env.example and Compose placeholders, code defaults, and test fixtures.
KNOWN_PUBLIC_SECRET_SHA256: frozenset[str] = frozenset(
    {
        # BEGIN GENERATED FINGERPRINTS
        # guilddesk_secret_jwt_signing_key
        "01309ea4a60e4f5570f8f620662ec785d94ba9bd3aeae8d6ee5c19bea0514eed",
        # guilddesk_secret_token_hash_pepper
        "0385b04fdb5156c112a5e127c09ecf00aabae4c0096c5f505f07d327361809ff",
        # guilddesk_secret_jwt_signing_key
        "08ced3714d6a68e568465c9860007d4564624335b2880a66f92f4ed462c731d9",
        # token_pepper
        "1d8a792c965023902a186d33875eb9501b12da291285fbd77747713b0ddb58c6",
        # guilddesk_secret_jwt_signing_key, guilddesk_secret_token_hash_pepper
        "1e7aa31aa660d8ee12406a65a035b9cce18c34c2ef2069a7e6360f4f02f13ed3",
        # pepper, token_pepper
        "1fb5f6f16e1b472a8d7bbf5a449419a7592cc94bd6decce12e3ff66363c13439",
        # secret
        "252aef09bc0eff6898332d314439dd9eb7d9b7e7de0c95c9f580724065328990",
        # signing_key
        "2eae0511df4e58ec738ec1f8661a46876269c0b5534fbf993af0cdc23b54949c",
        # guilddesk_secret_token_hash_pepper
        "2f4689d3eb94e373feebf3a535d86d02c13cab21fdf6444e34fe52c4a9f2efa1",
        # discord_bot_token
        "3a33722b9a250ca3c820f696045d29ed8767dccc275d1c2a3e7cc88e54bcbed1",
        # guilddesk_secret_jwt_signing_key, signing_key
        "3ba3f5f43b92602683c19aee62a20342b084dd5971ddd33808d81a328879a547",
        # guilddesk_secret_field_encryption_key
        "4105d609cdfcf79a2a9bbd37cfda4527edda249dec350908a8842d99369c0339",
        # ai_openai_api_key
        "50e9336580ad851c14c9573b3219e9e55aa182f4f318d75477a0f7df0a8a512f",
        # jwt_signing_key
        "51dd12fa6e0ae1acbdcb28ec5150f196af5a8a5c43b33b535f2da6636aa21555",
        # recovery_code_pepper
        "521a64127e097a4531664d4bf8ae716c88cdb70eb9217e738ebdcaaf2cbba0d4",
        # shared_secret
        "547cc48528c1cb9fe42e38a9b547856fe7e4972987ed2253430356ced806a902",
        # discord_bot_service_secret, guilddesk_secret_discord_bot_service_secret, guilddesk_se...
        "594f16f52d089b125f79a544eeda4b2c6a0dfbb8b1cae3e09e2176ebeb27997c",
        # database_url password
        "5e884898da28047151d0e56f8dc6292773603d0d6aabbdd62a11ef721d1542d8",
        # discord_bot_token
        "617170cfaedfe56d0e4e3390b380ecd67dacfe1b3075a02be1127bb6f1661210",
        # discord_bot_token
        "64a71870aa48b1b6f213f47ad097aa371c4b5ee71ba6a1acced68fcce4b68e7e",
        # rabbitmq_url password
        "7b56b53f9cf7603227b6b87516e26a6a4d9ebedc73f38d5edd72cd5347a583b6",
        # rabbitmq_default_pass, rabbitmq_password, rabbitmq_url password
        "84983c60f7daadc1cb8698621f802c0d9f9a3c3c295c810748fb048115c186ec",
        # guilddesk_secret_token_hash_pepper
        "85b9085811b55d5ed759411c9822235f909ad72bf28eb1bc4ddc4e09601f1cf4",
        # platform_service_secret
        "8fd6a6a78f5857d7ba1cfe9033bffeec86da2ba6a4bd60a6f833209d9d3e390d",
        # recovery_code_pepper, refresh_token_pepper, secret_pepper, token_pepper
        "92809ab604c9377285fbbcf82c4f30db65f107ecfd7217c7e62c17a2b3be7633",
        # s3_access_key
        "a0561fd649cdb6baa784055f051bad796ea0afef17fca38219549deeba4e8c1a",
        # database_url password, minio_root_user, postgres_password, s3_access_key
        "a06ce715788fae55a3e9c9ef363c168700bce17a71f8a9d853b51273475decd5",
        # signing_key
        "a30534a53b23547377ddccbd1ac85a8a84c13db43493c16e55a6abc7b0eba634",
        # guilddesk_secret_jwt_signing_key
        "b1ece9c2fe2fabd134f2567afa9f97f660ca822dd704182ddf4ad22cc0097c50",
        # guilddesk_secret_token_hash_pepper
        "b74e475685fce884727c00c1016e240bbe5dab544453a34569cda1f9131859b8",
        # guilddesk_secret_field_encryption_key
        "b8a0d1a281da4f47be7766b472f5dc748d2461a6e86aa6dc3fa59e0db398f7ef",
        # guilddesk_secret_token_hash_pepper, signing_key
        "bdb339768bc5e4fecbe55a442056919b2b325907d49bcbf3bf8de13781996a83",
        # minio_root_password, s3_secret_key
        "c382aaf1b0bc1d7db07ab0ea944454d62afa992bcd184b3479eccd57b3005223",
        # discord_bot_token
        "c7ec7c548f5992a239dc52fea748b808b408fe083c4625e9aa6ffe717343f9c1",
        # signing_key
        "ca85f89390eae48904b49cfa649c7361af33871ba2bf7307afb9167312fe6b30",
        # guilddesk_secret_discord_bot_service_secret
        "cd93782b7fb95559de14f738b65988af85d41dc1565f7c7d1ed2d035665b519c",
        # token_pepper
        "d3fc62e3b43b8dc1721a0820a1385281c9b76bc37f131e825a69168c34ac9c00",
        # x-guilddesk-bot-secret
        "ea84604d1573d51eda795c3109388cf3804fc85207a9da1a98e2b68eb54481b0",
        # signing_key
        "f10f781241e2246678b6b45c857069208152a53863e47fac33f607ab405006f4",
        # field_encryption_key, guilddesk_secret_field_encryption_key
        "fa948ea79c5d65f7ca0f481cd656f92402e037f66d13d5f9ef789bdf24bc053e",
        # client_secret, oauth_discord_client_secret
        "fdce8e4a65b70d186bd77cba2e0c580dcf1c6497da9f1b70eed849497e1f8ba2",
        # END GENERATED FINGERPRINTS
    }
)


def secret_fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def is_publicly_known(value: str) -> bool:
    candidates = {value, value.strip()}
    return any(
        secret_fingerprint(candidate) in KNOWN_PUBLIC_SECRET_SHA256 for candidate in candidates
    )


def provided_secret_problems(setting: str, value: str | None) -> list[str]:
    """Rules for a credential issued by someone else (API key, SMTP/S3 credential, token)."""
    if value is None or not value.strip():
        return []  # optional third-party credentials; required ones are checked by the caller
    if is_publicly_known(value):
        return [
            f"{setting} is publicly known (it is published in this repository); "
            "use the real credential"
        ]
    return []


def generated_secret_problems(setting: str, value: str | None) -> list[str]:
    """Rules for a secret this deployment generates (signing keys, peppers, shared secrets)."""
    if value is None or not value.strip():
        return [f"{setting} must be set in staging/production"]
    if is_publicly_known(value):
        return [
            f"{setting} is publicly known (it is published in this repository); "
            "generate a new random value"
        ]
    problems: list[str] = []
    if len(value) < MIN_GENERATED_SECRET_LENGTH:
        problems.append(f"{setting} must be at least {MIN_GENERATED_SECRET_LENGTH} characters")
    if (
        len(set(value)) < MIN_DISTINCT_CHARACTERS
        or _REPEATED_CHARACTER.search(value)
        or _is_periodic(value)
    ):
        problems.append(f"{setting} is too repetitive to be random; generate a new random value")
    lowered = value.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        problems.append(
            f"{setting} looks like a placeholder or hand-written value; generate a new random value"
        )
    return problems


def key_bytes_problems(setting: str, key: bytes) -> list[str]:
    """Rules for decoded binary key material (for example the 32 bytes of a Fernet key)."""
    if len(set(key)) < MIN_DISTINCT_KEY_BYTES:
        return [f"{setting} is not random; generate a new key"]
    return []


def _is_periodic(value: str) -> bool:
    length = len(value)
    for unit in range(1, length // 2 + 1):
        if length % unit == 0 and value[:unit] * (length // unit) == value:
            return True
    return False
