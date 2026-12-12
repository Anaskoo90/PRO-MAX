# scripts

Operational scripts.

- `ops/backup.sh`: compressed, checksummed PostgreSQL backup with a manifest.
- `ops/restore-verify.sh`: restores a backup into a new, empty database and verifies it.

See `docs/operations/mvp-runbook.md` for usage. Tested by
`services/platform/tests/ops/test_backup_restore.py`.
