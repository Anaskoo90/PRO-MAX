"""Find every secret value the repository publishes (test helper for PR 1, finding S1).

The repository is public, so any value written in it for a secret setting is known to
everyone. This scans the places such values live and returns them, so tests can prove that
staging/production refuses each one. Nothing here prints a value.

Scanned:
- CI workflows, every ``.env.example`` and the Compose file: ``NAME: value`` / ``NAME=value``
  lines for secret settings, and passwords inside connection URLs;
- Python in the platform, the bot and both test suites: string constants given to a secret
  setting (dict entries, keyword arguments, ``setenv``, assignments, annotated defaults)
  and every ``SecretStr("...")`` literal.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]

_SECRET_SETTING_NAMES = frozenset(
    {
        "jwt_signing_key",
        "token_hash_pepper",
        "field_encryption_key",
        "discord_bot_service_secret",
        "platform_service_secret",
        "discord_bot_token",
        "smtp_password",
        "oauth_discord_client_secret",
        "s3_access_key",
        "s3_secret_key",
        "ai_openai_api_key",
        "ai_anthropic_api_key",
        "minio_root_user",  # doubles as the S3 access key in Compose
        "minio_root_password",
        "rabbitmq_password",
        "rabbitmq_default_pass",
        "postgres_password",
        "x-guilddesk-bot-secret",
        "bot_service_secret",
        "client_secret",
        "shared_secret",
        "signing_key",
        "secret",
    }
)
_CONNECTION_URL_NAMES = frozenset({"database_url", "redis_url", "rabbitmq_url"})
_VARIABLE_DEFAULT = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*):?-([^}]*)\}")
_LINE = re.compile(r"""^\s*-?\s*([A-Za-z][A-Za-z0-9_.-]*)\s*[:=]\s*["']?([^"'#\s]*)["']?""")


@dataclass(frozen=True)
class PublishedSecret:
    setting: str
    location: str  # path relative to the repository root
    value: str

    def __repr__(self) -> str:  # never show the value in a test report
        return f"PublishedSecret(setting={self.setting!r}, location={self.location!r})"


def is_secret_setting_name(name: str) -> bool:
    normalized = name.lower().lstrip("_")
    return (
        normalized in _SECRET_SETTING_NAMES
        or normalized.startswith("guilddesk_secret_")
        or normalized.endswith("pepper")
        or normalized.endswith("signing_key")
    )


def _url_password(value: str) -> str | None:
    if "://" not in value:
        return None
    try:
        password = urlsplit(value).password
    except ValueError:
        return None
    return unquote(password) if password else None


def _usable(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "${" not in value


def _text_files() -> list[Path]:
    files = [
        *REPOSITORY_ROOT.glob(".github/workflows/*.yml"),
        REPOSITORY_ROOT / "infrastructure/docker/docker-compose.yml",
    ]
    files += [
        path
        for path in REPOSITORY_ROOT.glob("**/.env.example")
        if "node_modules" not in path.parts
    ]
    return [path for path in files if path.is_file()]


def _python_files() -> list[Path]:
    roots = [
        REPOSITORY_ROOT / "services/platform/app",
        REPOSITORY_ROOT / "services/platform/tests",
        REPOSITORY_ROOT / "discord_bot",
    ]
    return [
        path
        for root in roots
        for path in root.rglob("*.py")
        if "__pycache__" not in path.parts
    ]


def secrets_in_config_text(location: str, text: str) -> list[PublishedSecret]:
    found: list[PublishedSecret] = []
    for raw_line in text.splitlines():
        # Compose fallbacks: ${NAME:-value} publishes value whenever NAME is unset.
        for name, value in _VARIABLE_DEFAULT.findall(raw_line):
            if _usable(value) and is_secret_setting_name(name):
                found.append(PublishedSecret(name, location, value))
        line = _VARIABLE_DEFAULT.sub(lambda match: match.group(2), raw_line)
        match = _LINE.match(line)
        if not match:
            continue
        name, value = match.group(1), match.group(2)
        if not _usable(value):
            continue
        if is_secret_setting_name(name):
            found.append(PublishedSecret(name, location, value))
        elif name.lower() in _CONNECTION_URL_NAMES and (password := _url_password(value)):
            found.append(PublishedSecret(f"{name} password", location, password))
    return list(dict.fromkeys(found))  # a Compose default line matches twice


def _constant_string(node: ast.AST | None) -> str | None:
    """A string literal, or one built only from literals ("t" * 64, "a" + "b")."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp):
        left, right = node.left, node.right
        if isinstance(node.op, ast.Add):
            parts = (_constant_string(left), _constant_string(right))
            return parts[0] + parts[1] if None not in parts else None
        if isinstance(node.op, ast.Mult):
            for text_node, count_node in ((left, right), (right, left)):
                text = _constant_string(text_node)
                if (
                    text is not None
                    and isinstance(count_node, ast.Constant)
                    and type(count_node.value) is int
                    and 0 < count_node.value <= 4096
                ):
                    return text * count_node.value
    return None


def secrets_in_python_text(location: str, text: str) -> list[PublishedSecret]:
    found: list[PublishedSecret] = []
    tree = ast.parse(text)

    def add(name: str, node: ast.AST | None) -> None:
        value = _constant_string(node)
        if value is not None and _usable(value):
            if is_secret_setting_name(name):
                found.append(PublishedSecret(name, location, value))
            elif name.lower() in _CONNECTION_URL_NAMES and (password := _url_password(value)):
                found.append(PublishedSecret(f"{name} password", location, password))

    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    add(key.value, value)
        elif isinstance(node, ast.keyword) and node.arg:
            add(node.arg, node.value)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    add(target.id, node.value)
                elif isinstance(target, ast.Attribute):
                    add(target.attr, node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            add(node.target.id, node.value)
        elif isinstance(node, ast.Call):
            func = node.func
            func_name = getattr(func, "attr", None) or getattr(func, "id", None)
            if func_name == "SecretStr" and node.args:
                add("secret", node.args[0])
            elif func_name == "setenv" and len(node.args) >= 2:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    add(first.value, node.args[1])
    return found


def _location(path: Path) -> str:
    return str(path.relative_to(REPOSITORY_ROOT))


def published_secrets() -> list[PublishedSecret]:
    found: list[PublishedSecret] = []
    for path in _text_files():
        found.extend(secrets_in_config_text(_location(path), path.read_text(encoding="utf-8")))
    for path in _python_files():
        found.extend(secrets_in_python_text(_location(path), path.read_text(encoding="utf-8")))
    return found
