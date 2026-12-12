# shellcheck shell=bash
# Turns a DATABASE_URL (postgresql://user:pass@host:port/db, optionally postgresql+asyncpg://...)
# into libpq variables, so the password reaches pg_dump/psql through PGPASSWORD only: never on a
# command line (visible in `ps`) and never printed.
pg_env_from_url() {
  local url="$1" prefix="${2:-}" exports
  # Captured first: `eval "$(...)"` alone would succeed even when the URL is refused.
  exports="$(python3 - "$url" "$prefix" <<'PY'
import shlex, sys
from urllib.parse import unquote, urlsplit
url, prefix = sys.argv[1], sys.argv[2]
u = urlsplit(url.replace("+asyncpg", "", 1))
if u.scheme not in ("postgresql", "postgres") or not u.path.strip("/"):
    sys.exit("not a postgresql:// URL with a database name")
from urllib.parse import parse_qsl
query = dict(parse_qsl(u.query, keep_blank_values=True))
# The app's URLs use asyncpg's ?ssl=verify-full|verify-ca|require; libpq calls it sslmode. Any
# other parameter is refused rather than dropped, so TLS or a socket path is never lost silently.
sslmode = query.pop("ssl", None) or query.pop("sslmode", None)
socket_host = query.pop("host", None)
if query:
    sys.exit("unsupported URL parameters: " + ", ".join(sorted(query)))
if sslmode is not None and sslmode not in ("disable", "allow", "prefer", "require", "verify-ca", "verify-full"):
    sys.exit("unsupported ssl mode in the URL")
values = {
    "PGHOST": socket_host or u.hostname or "localhost",
    "PGPORT": str(u.port or 5432),
    "PGUSER": unquote(u.username or ""),
    "PGPASSWORD": unquote(u.password or ""),
    "PGDATABASE": u.path.lstrip("/"),
}
if sslmode is not None:
    values["PGSSLMODE"] = sslmode
for key, value in values.items():
    print(f"export {prefix}{key}={shlex.quote(value)}")
PY
)" || return 1
  eval "$exports"
}
