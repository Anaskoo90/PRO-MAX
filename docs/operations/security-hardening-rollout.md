# Rollout: PR #3 security hardening (P0 + C1–C13)

Applies to `fix/p0-concurrency-and-proxy`. Migrations: 0016, 0017, 0018. Do not merge or deploy before the PR has been independently reviewed.

## 1. Before the deploy

- **Back up** the database (point-in-time recovery or a fresh snapshot).
- **Check for duplicate refresh-token hashes.** 0016 refuses to run if any exist (they should be impossible):
  `SELECT refresh_token_hash, count(*) FROM identity.sessions GROUP BY 1 HAVING count(*) > 1;`
- **Check for inconsistent approval rows.** 0017 refuses to run if any exist:
  `SELECT count(*) FROM workflow_engine.workflow_approval_requests WHERE NOT ((status = 'pending' AND decided_by IS NULL AND decided_at IS NULL) OR (status <> 'pending' AND decided_by IS NOT NULL AND decided_at IS NOT NULL));`
- **Look at the size of `identity.sessions`.** The migrations do not block reads, but the backfill and the `CONCURRENTLY` index builds take time proportional to the table. Measured: 3 M rows took about 90 s.
- **Check the configuration** (new and changed variables, all validated at startup; a wrong value stops the app from starting):

| Variable | Production value |
|---|---|
| `TRUSTED_PROXY_CIDRS` | JSON list of the load balancers' **own** addresses, e.g. `["203.0.113.10"]`. Empty if the API is not behind a proxy. Anything broader than /24 (IPv4) or /64 (IPv6) is refused unless `TRUSTED_PROXY_ALLOW_BROAD_NETWORKS=true`; never list a network clients can reach the API from. Keep uvicorn's `--no-proxy-headers`. |
| `CORS_ALLOWED_ORIGINS` | Explicit HTTPS origins of the web app. `*` is refused (CORS now runs with credentials). |
| `WEB_APP_BASE_URL` | HTTPS URL of the web app. Its origin is allowed for cookie sessions. The web app and the API must be **same-site** (e.g. `app.example.com` and `api.example.com`); SameSite=Strict cookies are not sent cross-site. |
| `AUTH_COOKIE_SECURE` | `true` (required in staging/production). |
| `AUTH_COOKIE_SAMESITE` | `strict` (default). `lax` only if a same-site top-level navigation flow needs it. |
| `SESSION_CLEANUP_*` | Defaults: enabled, every 3600 s, batches of 500, at most 200 batches per run, 30 days retention. |
| `DISCORD_CLEANUP_STALE_GLOBAL_COMMANDS` (bot) | `true` (default). `DISCORD_GUILD_ID` is now ignored. |

## 2. Migrations (before the new application version)

`alembic upgrade head` from `services/platform`. Every step is idempotent: if a run fails (for example a lock timeout after its retries), run it again.

- **0016 (session families).** Catalog-only changes under `lock_timeout = 1s` with retries; batched backfill; three indexes built `CONCURRENTLY`; validation scans hold only SHARE UPDATE EXCLUSIVE (reads and writes continue). The only exclusive locks are millisecond catalog changes. The old application version keeps working against the new schema.
- **0017 (approval decisions).** Adds a NOT VALID CHECK, validates it in its own transaction, then creates a trigger. CREATE TRIGGER briefly takes SHARE ROW EXCLUSIVE on `workflow_approval_requests`: writes to that table only, milliseconds.
- **0018 (cleanup index).** One `CREATE INDEX CONCURRENTLY`.
- **Offline mode** (`--sql`) emits plain statements in one transaction and is **not** online-safe. Use it only in a maintenance window.

Rollback: `alembic downgrade 0015` drops the new structures without touching any session row. Roll back the application **first**: the new code needs the new columns.

## 3. Deploy the backend, then the web app

1. **Backend first.** It serves both contracts: cookie mode for the new web build, and the JSON-body refresh token for everything else, including old web builds still open in browsers.
2. **Then the web build.** On first load it moves an old `localStorage` session into the HttpOnly cookie and deletes the stored copy. Users stay signed in.
3. **Discord bot.** On its first `on_ready` it deletes the global copies of its own commands, once every guild it is in has synced its guild copy.

Expected one-off effects:
- MFA challenges issued before the deploy are refused (they lack the new claim; 5-minute lifetime).
- Logins older than the new absolute lifetime (7 days, or 90 with remember-me, counted from the login) end at their next refresh.

## 4. After the deploy

- **Logs to watch:**
  - `session_cleanup_completed` (hourly; families/rows deleted, lock timeouts, duration) and any `session_cleanup_failed`;
  - `refresh_token_reuse_detected` (each one is a possible stolen token);
  - `stale_global_commands_removed` (bot, once) and any `stale_global_command_cleanup_failed`.
- **Session cleanup** can also be run on demand or from cron: `python -m app.identity.cleanup_sessions` (JSON report, exit 1 on failure). It is safe to run next to the scheduler and on several replicas, because only one run works at a time.
- **Check a real login in a browser:**
  - DevTools → Application → Cookies shows `__Secure-gd_refresh` (HttpOnly, Secure, Strict, path `/api/v1/auth`);
  - Local Storage holds no `guilddesk.auth.session`;
  - a reload keeps you signed in;
  - logout removes the cookie.
- **Check client IPs.** Confirm that session records and audit entries show real client IPs, not the load balancer's.
