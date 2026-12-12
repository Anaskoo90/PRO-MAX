#!/usr/bin/env bash
# Back up the GuildDesk database to a compressed, checksummed pg_dump file.
#
#   BACKUP_DATABASE_URL=postgresql://user:pass@host:5432/guilddesk scripts/ops/backup.sh /backups
#
# Writes <dir>/guilddesk-<UTC timestamp>.dump (custom format, restorable with pg_restore), a
# .sha256 and a .manifest (migration revision and table list, read just before the dump). Prints only the file name and size. Exit code is non-zero on any failure, so
# a scheduler (cron, CI, the host's job runner) can alert on it.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=_pg_env.sh
source "$here/_pg_env.sh"

: "${BACKUP_DATABASE_URL:?set BACKUP_DATABASE_URL}"
out_dir="${1:?usage: backup.sh <output-directory>}"
mkdir -p "$out_dir"
umask 077  # dumps contain personal data: owner-readable only

pg_env_from_url "$BACKUP_DATABASE_URL"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
file="$out_dir/guilddesk-$stamp.dump"

{
  echo "revision=$(psql -XAtq -c 'SELECT version_num FROM identity.alembic_version')"
  psql -XAtq -c "SELECT 'table=' || schemaname || '.' || relname FROM pg_stat_user_tables ORDER BY 1"
} > "$file.manifest"
pg_dump --format=custom --compress=6 --no-owner --no-privileges --file="$file.partial"
mv "$file.partial" "$file"
(cd "$out_dir" && sha256sum "$(basename "$file")" > "$(basename "$file").sha256")
echo "backup written: $(basename "$file") ($(du -h "$file" | cut -f1))"
