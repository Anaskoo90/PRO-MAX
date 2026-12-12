# shellcheck shell=bash
# Turns a DATABASE_URL (postgresql://user:pass@host:port/db, optionally postgresql+asyncpg://...)
# into libpq variables, so the password reaches pg_dump/psql through PGPASSWORD only: never on a
# command line (visible in `ps`) and never printed.
pg_env_from_url() {
  local url="$1" prefix="${2:-}"
  eval "$(python3 - "$url" "$prefix" <<'PY'
import shlex, sys
from urllib.parse import unquote, urlsplit
url, prefix = sys.argv[1], sys.argv[2]
u = urlsplit(url.replace("+asyncpg", "", 1))
if u.scheme not in ("postgresql", "postgres") or not u.path.strip("/"):
    sys.exit("not a postgresql:// URL with a database name")
values = {
    "PGHOST": u.hostname or "localhost",
    "PGPORT": str(u.port or 5432),
    "PGUSER": unquote(u.username or ""),
    "PGPASSWORD": unquote(u.password or ""),
    "PGDATABASE": u.path.lstrip("/"),
}
for key, value in values.items():
    print(f"export {prefix}{key}={shlex.quote(value)}")
PY
)"
}
