#!/usr/bin/env bash
# Restore a backup into a NEW, empty database and prove it matches the source.
#
#   SOURCE_DATABASE_URL=postgresql://...@host/guilddesk \
#   TARGET_DATABASE_URL=postgresql://...@host/guilddesk_restore_check \
#   scripts/ops/restore-verify.sh /backups/guilddesk-20261212T020000Z.dump
#
# Refuses to touch a target database that already has tables (it never overwrites data). Always
# checks the dump's checksum, then the restored migration revision and table set against the
# .manifest written by backup.sh. With SOURCE_DATABASE_URL it also compares the row count of every
# table with the source: use that in drills against a quiet source (staging, a copy), since a live
# database changes after the backup was taken. Prints table names and counts only.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=_pg_env.sh
source "$here/_pg_env.sh"

dump="${1:?usage: restore-verify.sh <file.dump>}"
: "${TARGET_DATABASE_URL:?set TARGET_DATABASE_URL (a new, empty database)}"

# Without its .sha256 and .manifest the dump cannot be verified, only restored. Refuse that unless
# the caller says so explicitly, so a drill can never pass while checking nothing.
if [[ "${ALLOW_UNVERIFIED:-0}" != 1 ]]; then
  for sidecar in sha256 manifest; do
    if [[ ! -f "$dump.$sidecar" ]]; then
      echo "no .$sidecar next to the dump: refusing (set ALLOW_UNVERIFIED=1 to restore it unverified)" >&2
      exit 3
    fi
  done
fi
if [[ -f "$dump.sha256" ]]; then
  (cd "$(dirname "$dump")" && sha256sum --check --quiet "$(basename "$dump").sha256")
  echo "checksum ok"
else
  echo "no .sha256 next to the dump; skipping the checksum" >&2
fi

pg_env_from_url "$TARGET_DATABASE_URL"
existing="$(psql -XAtq -c "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')")"
if [[ "$existing" != "0" ]]; then
  echo "refusing: the target database already has $existing tables; restore into a new, empty database" >&2
  exit 2
fi

server_num="$(psql -XAtq -c 'SHOW server_version_num')"
tool_major="$(pg_restore --version | sed -E 's/[^0-9]*([0-9]+).*/\1/')"
if [ "${RESTORE_VIA_PSQL:-0}" = 1 ] || { [ "$tool_major" -ge 17 ] && [ "$server_num" -lt 170000 ]; }; then
  # pg_restore 17+ emits "SET transaction_timeout", which a pre-17 server rejects. Restore through
  # psql in one transaction, dropping only that session setting; any other error still stops it.
  echo "pg_restore $tool_major is newer than the server ($server_num); restoring via psql" >&2
  pg_restore --no-owner --no-privileges --file=- "$dump" \
    | sed '/^SET transaction_timeout = /d' \
    | psql -X -q -v ON_ERROR_STOP=1 --single-transaction >/dev/null
else
  pg_restore --no-owner --no-privileges --exit-on-error --dbname="$PGDATABASE" "$dump"
fi
echo "restore ok"

counts_sql="
SELECT format('%s.%s=%s', schemaname, relname,
       (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', schemaname, relname), false, true, '')))[1]::text)
FROM pg_stat_user_tables ORDER BY schemaname, relname;"
revision_sql="SELECT version_num FROM identity.alembic_version"

target_revision="$(psql -XAtq -c "$revision_sql")"
target_counts="$(psql -XAtq -c "$counts_sql")"
echo "restored revision: $target_revision"

if [[ -f "$dump.manifest" ]]; then
  manifest_revision="$(sed -n 's/^revision=//p' "$dump.manifest")"
  manifest_tables="$(sed -n 's/^table=//p' "$dump.manifest" | sort)"
  restored_tables="$(echo "$target_counts" | cut -d= -f1 | sort)"
  if [[ "$manifest_revision" != "$target_revision" ]]; then
    echo "MISMATCH: revision manifest=$manifest_revision restored=$target_revision" >&2
    exit 1
  fi
  if [[ "$manifest_tables" != "$restored_tables" ]]; then
    echo "MISMATCH: table set differs from the manifest:" >&2
    diff <(echo "$manifest_tables") <(echo "$restored_tables") >&2 || true
    exit 1
  fi
  echo "manifest ok: revision $target_revision, $(echo "$restored_tables" | grep -c .) tables"
else
  echo "no .manifest next to the dump; skipping the revision and table-set check" >&2
fi

if [[ -n "${SOURCE_DATABASE_URL:-}" ]]; then
  pg_env_from_url "$SOURCE_DATABASE_URL"
  source_revision="$(psql -XAtq -c "$revision_sql")"
  source_counts="$(psql -XAtq -c "$counts_sql")"
  if [[ "$source_revision" != "$target_revision" ]]; then
    echo "MISMATCH: revision source=$source_revision restored=$target_revision" >&2
    exit 1
  fi
  if ! diff <(echo "$source_counts") <(echo "$target_counts") >/dev/null; then
    echo "MISMATCH: row counts differ (source < > restored):" >&2
    diff <(echo "$source_counts") <(echo "$target_counts") >&2 || true
    exit 1
  fi
  echo "verified: revision and row counts of $(echo "$target_counts" | grep -c .) tables match the source"
fi
