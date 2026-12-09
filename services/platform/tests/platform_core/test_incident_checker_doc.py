"""Review finding F2: the environment checker documented in
docs/security/gitguardian-incident-42871909.md, run exactly as written there.

It must classify by the decoded key bytes (every spelling of a known key is caught), print
exactly one word from a fixed set, and never print the key, its bytes or a fingerprint.
Only the documented development key and keys generated per run are used. The incident's test
key is not in this file in any form: the checker runs with a random stand-in's fingerprint in
place of the documented one, and a separate test pins the document's checker to the documented
fingerprint (the same one the application refuses).
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

DOC = Path(__file__).resolve().parents[4] / "docs" / "security" / "gitguardian-incident-42871909.md"
WORDS = {"OK", "TEST-VALUE", "DEV-KEY", "NON-CANONICAL", "INVALID", "NOT-SET"}
URLSAFE = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"

DEV = base64.urlsafe_b64decode("MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
INCIDENT_FINGERPRINT = "fd333ce2ab597292eb191c37f59910119d58d213a06e68d07820dafc3a50a640"
DUMMY = os.urandom(32)  # stand-in for the incident's test key
RANDOM = os.urandom(32)
ALPHA = bytes([0xFB, 0xFF, 0xBF] * 10 + [0xFB, 0xFF])  # canonical text contains '-' and '_'


def _documented_program() -> str:
    match = re.search(r"```\npython3 -c '(.*?)' MODE\n```", DOC.read_text(), re.S)
    assert match, "checker not found in the incident document"
    return match.group(1)


def _program() -> str:
    """The documented checker, unchanged except that the stand-in's fingerprint replaces the
    incident fingerprint it looks for."""
    program = _documented_program()
    return program.replace(INCIDENT_FINGERPRINT, hashlib.sha256(DUMMY).hexdigest())


def test_the_documented_checker_looks_for_the_refused_incident_fingerprint() -> None:
    from app.platform_core.configuration.settings import _KNOWN_PUBLIC_FIELD_ENCRYPTION_KEY_SHA256

    program = _documented_program()
    assert f'T="{INCIDENT_FINGERPRINT}"' in program
    assert frozenset({INCIDENT_FINGERPRINT}) == _KNOWN_PUBLIC_FIELD_ENCRYPTION_KEY_SHA256
    assert program.count(INCIDENT_FINGERPRINT) == 1


def _non_canonical(raw: bytes) -> list[str]:
    body = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    index = URLSAFE.index(body[-1])
    base = index & ~0b11
    return [body[:-1] + URLSAFE[i] + "=" for i in range(base, base + 4) if i != index]


def _run(value: str | None, mode: str) -> str:
    env = {k: v for k, v in os.environ.items() if k != "GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY"}
    if mode == "env" and value is not None:
        env["GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY"] = value
    result = subprocess.run(
        [sys.executable, "-c", _program(), mode],
        input=(value or "") if mode == "stdin" else None,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.stdout + result.stderr


def _cases() -> list[tuple[str, str | None, str, str]]:
    """(label, value, mode, expected). The first 12 are the cases from the final review."""
    canon = lambda raw: base64.urlsafe_b64encode(raw).decode()  # noqa: E731
    cases = [("dummy canonical", canon(DUMMY), "env", "TEST-VALUE")]
    cases += [
        (f"dummy non-canonical {i}", v, "env", "TEST-VALUE")
        for i, v in enumerate(_non_canonical(DUMMY))
    ]
    cases += [("dev canonical", canon(DEV), "env", "DEV-KEY")]
    cases += [
        (f"dev non-canonical {i}", v, "env", "DEV-KEY") for i, v in enumerate(_non_canonical(DEV))
    ]
    cases += [
        ("random key", canon(RANDOM), "env", "OK"),
        ("unset", None, "env", "NOT-SET"),
        ("garbage", "not-a-key", "env", "INVALID"),
        ("dummy via pipe with newline", canon(DUMMY) + "\n", "stdin", "TEST-VALUE"),
    ]
    assert len(cases) == 12
    cases += [
        ("random key via pipe", canon(RANDOM) + "\n", "stdin", "OK"),
        ("random key, standard alphabet", base64.b64encode(ALPHA).decode(), "env", "OK"),
        ("random key, non-canonical bits", _non_canonical(RANDOM)[0], "env", "NON-CANONICAL"),
        ("random key, trailing space", canon(RANDOM) + " ", "env", "NON-CANONICAL"),
        ("random key, mixed alphabets", canon(ALPHA).replace("-", "+", 1), "env", "NON-CANONICAL"),
        ("dummy, trailing space", canon(DUMMY) + " ", "env", "TEST-VALUE"),
        ("dummy, standard alphabet", base64.b64encode(DUMMY).decode(), "env", "TEST-VALUE"),
        ("empty pipe", "", "stdin", "NOT-SET"),
        ("31 bytes", canon(b"x" * 31), "env", "INVALID"),
        ("33 bytes", canon(b"x" * 33), "env", "INVALID"),
        ("non-ascii", canon(RANDOM)[:-2] + "é=", "env", "INVALID"),
        ("missing padding", canon(RANDOM).rstrip("="), "env", "INVALID"),
    ]
    return cases


CASES = _cases()


@pytest.mark.parametrize(("label", "value", "mode", "expected"), CASES, ids=[c[0] for c in CASES])
def test_the_documented_checker_classifies_by_key_bytes(label, value, mode, expected) -> None:
    output = _run(value, mode)
    word = output.strip()
    right = word == expected
    assert word in WORDS, f"{label}: output is not one of the allowed words"
    assert right, f"{label}: wrong classification"


@pytest.mark.parametrize(("label", "value", "mode", "expected"), CASES, ids=[c[0] for c in CASES])
def test_the_documented_checker_never_prints_key_material(label, value, mode, expected) -> None:
    output = _run(value, mode)
    forbidden = [
        hashlib.sha256(DUMMY).hexdigest()[:16],
        hashlib.sha256(DEV).hexdigest()[:16],
        DUMMY.hex(),
        DEV.hex(),
        RANDOM.hex(),
        INCIDENT_FINGERPRINT[:16],
    ]
    if value and value.strip():
        forbidden.append(value.strip())
    leaked = [f for f in forbidden if f and f in output]
    single_line = output.count("\n") <= 1
    assert leaked == [], f"{label}: output contains key material"
    assert single_line, f"{label}: output is more than one word"
