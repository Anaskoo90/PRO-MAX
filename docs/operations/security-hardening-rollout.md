# Rollout: PR #3 security hardening (P0 + C1–C13)

Applies to `fix/p0-concurrency-and-proxy`. Migrations: 0016, 0017, 0018, 0019. Do not merge or deploy before the PR has been independently reviewed.

## 1. Before the deploy

- **Back up** the database (point-in-time recovery or a fresh snapshot).
- **Check for duplicate refresh-token hashes.** 0016 refuses to run if any exist (they should be impossible):
  `SELECT refresh_token_hash, count(*) FROM identity.sessions GROUP BY 1 HAVING count(*) > 1;`
- **Check for inconsistent approval rows.** 0017 refuses to run if any exist:
  `SELECT count(*) FROM workflow_engine.workflow_approval_requests WHERE NOT ((status = 'pending' AND decided_by IS NULL AND decided_at IS NULL) OR (status <> 'pending' AND decided_by IS NOT NULL AND decided_at IS NOT NULL));`
- **Look for historical self-approvals.** 0019 does not refuse them, but leaves its CHECK unvalidated (new rows are still enforced) and prints how many there are. Review them before or after the deploy:
  `SELECT id, requested_by, decided_at FROM workflow_engine.workflow_approval_requests WHERE status = 'approved' AND decided_by = requested_by;`
- **Check the field-encryption key** in every environment with the procedure in `docs/security/gitguardian-incident-42871909.md`. The new version refuses to start in staging/production if the key is the publicly known test value from that incident; if the check says `TEST-VALUE`, plan a key rotation before deploying.
- **Look at the size of `identity.sessions`.** The migrations do not block reads, but the backfill and the `CONCURRENTLY` index builds take time proportional to the table. Measured: 3 M rows took about 90 s.
- **Check the configuration** (new and changed variables, all validated at startup; a wrong value stops the app from starting):

| Variable | Production value |
|---|---|
| `ENVIRONMENT` | **Required, no default.** Exactly `staging` or `production` (lowercase). The API, migrations, CLIs and the Discord bot now refuse to start without it; before, a missing value started as `local` and skipped every staging/production check. |
| `GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY` | Unchanged key, canonical base64 as `Fernet.generate_key()` writes it. Non-canonical spellings (whitespace, padding, mixed alphabets, non-zero unused bits) are now refused in every environment, and the development key and the incident 42871909 dummy are refused in staging/production in any spelling. Check first with the procedure in `docs/security/gitguardian-incident-42871909.md`; never replace the key to fix a `NON-CANONICAL` result. |
| `TRUSTED_PROXY_CIDRS` | JSON list of the load balancers' **own** addresses, e.g. `["203.0.113.10"]`. Empty if the API is not behind a proxy. Anything broader than /24 (IPv4) or /64 (IPv6) is refused unless `TRUSTED_PROXY_ALLOW_BROAD_NETWORKS=true`; never list a network clients can reach the API from. Keep uvicorn's `--no-proxy-headers`. |
| `CORS_ALLOWED_ORIGINS` | Explicit HTTPS origins of the web app. `*` is refused (CORS now runs with credentials). |
| `WEB_APP_BASE_URL` | HTTPS URL of the web app. Its origin is allowed for cookie sessions. The web app and the API must be **same-site** (e.g. `app.example.com` and `api.example.com`); SameSite=Strict cookies are not sent cross-site. |
| `AUTH_COOKIE_SECURE` | `true` (required in staging/production). |
| `AUTH_COOKIE_SAMESITE` | `strict` (default). `lax` only if a same-site top-level navigation flow needs it. |
| `OAUTH_DISCORD_PKCE` | `off` (default). Set `s256` only after `python -m app.identity.verify_oauth_pkce discord` has passed against a staging Discord application (see `docs/api/oauth-flow-binding.md`). |
| `SESSION_CLEANUP_*` | Defaults: enabled, every 3600 s, batches of 500, at most 200 batches per run, 30 days retention. |
| `DISCORD_CLEANUP_STALE_GLOBAL_COMMANDS` (bot) | `true` (default). `DISCORD_GUILD_ID` is now ignored. |

## 2. Migrations (before the new application version)

`alembic upgrade head` from `services/platform`. Every step is idempotent: if a run fails (for example a lock timeout after its retries), run it again.

- **0016 (session families).** Catalog-only changes under `lock_timeout = 1s` with retries; batched backfill; three indexes built `CONCURRENTLY`; validation scans hold only SHARE UPDATE EXCLUSIVE (reads and writes continue). The only exclusive locks are millisecond catalog changes. The old application version keeps working against the new schema.
- **0017 (approval decisions).** Adds a NOT VALID CHECK, validates it in its own transaction, then creates a trigger. CREATE TRIGGER briefly takes SHARE ROW EXCLUSIVE on `workflow_approval_requests`: writes to that table only, milliseconds.
- **0018 (cleanup index).** One `CREATE INDEX CONCURRENTLY`.
- **0019 (no self-approval).** Adds a NOT VALID CHECK (`decided_by <> requested_by` for approved rows), then validates it in its own transaction if no historical row violates it.
- **Schema check.** Every Alembic run ends by verifying that every index, constraint and trigger of the revision it stamped exists and is valid. If one is missing (for example after an interrupted run), it stops with an error naming the objects and the repair: `alembic downgrade 0015 && alembic upgrade head`. Each migration also runs in its own transaction, so a failure leaves the version at the last migration that completed.
- **Offline mode** (`--sql`) emits plain statements in one transaction and is **not** online-safe. Use it only in a maintenance window.

Rollback: `alembic downgrade 0015` drops the new structures without touching any session row. Roll back the application **first**: the new code needs the new columns. Each downgrade step is a single transaction under `lock_timeout = 1s`: if it fails (a lock timeout, a dependent object), nothing of that step is dropped and the version stays where it was, so it is safe to run again. Do not run `alembic downgrade base` on a database with data: it drops every table.

## 3. Deploy the backend, then the web app

1. **Backend first.** It serves both contracts: cookie mode for the new web build, and the JSON-body refresh token for everything else, including old web builds still open in browsers.
2. **Then the web build.** On first load it moves an old `localStorage` session into the HttpOnly cookie and deletes the stored copy. Users stay signed in.
3. **Discord bot.** On its first `on_ready` it deletes the global copies of its own commands, once every guild it is in has synced its guild copy.

Expected one-off effects:
- MFA challenges issued before the deploy are refused (they lack the new claim; 5-minute lifetime).
- Changing the password, enabling MFA or disabling MFA now ends the user's other logins (every other device signs in again); the login that made the change stays. Each is audited as `other_sessions_revoked_after_<reason>`.
- In a browser that signs in again (or into another account), the login held by the old cookie is ended rather than left valid.
- Self-approval of a workflow step is refused (403 `FORBIDDEN`); the requester can still withdraw by rejecting.
- Requesting an approval is refused (409 `CONFLICT`, rule `no_independent_approver`) when no active member other than the requester could decide it, as in a single-member organization. Invite a member with access to the workflow first. There is no self-approval or self-attestation path.
- OAuth: `/authorize` now returns a `binding` (or, in cookie mode, sets the HttpOnly cookie `__Secure-gd_oauth`, SameSite=Lax, path `/api/v1/auth/oauth2`, 10 minutes). The callback must present it; a state alone is refused. Flows started before the deploy fail once and must be restarted. **Breaking for API clients** of the OAuth endpoints: they must send `binding` with the callback. Full client migration guide: `docs/api/oauth-flow-binding.md`.
- Logins older than the new absolute lifetime (7 days, or 90 with remember-me, counted from the login) end at their next refresh.

## 4. After the deploy

- **Logs to watch:**
  - `session_cleanup_completed` (hourly; families/rows deleted, `families_skipped_locked`, lock timeouts, duration) and any `session_cleanup_failed`;
  - `session_cleanup_rows_locked` (warning): some dead logins could not be deleted because another transaction held their rows. They are skipped, the rest of the run continues, and they are retried next run. If the same warning repeats every hour, look for a long-running transaction;
  - `refresh_token_reuse_detected` (each one is a possible stolen token);
  - `stale_global_commands_removed` (bot, once) and any `stale_global_command_cleanup_failed`.
- **Session cleanup** can also be run on demand or from cron: `python -m app.identity.cleanup_sessions` (JSON report, exit 1 on failure). It is safe to run next to the scheduler and on several replicas, because only one run works at a time.
- **Check a real login in a browser:**
  - DevTools → Application → Cookies shows `__Secure-gd_refresh` (HttpOnly, Secure, Strict, path `/api/v1/auth`);
  - Local Storage holds no `guilddesk.auth.session`;
  - a reload keeps you signed in;
  - logout removes the cookie.
- **Check client IPs.** Confirm that session records and audit entries show real client IPs, not the load balancer's.

## 5. Known limitations

- **No browser OAuth flow exists yet.** The web app has no OAuth sign-in; the OAuth endpoints are reachable only by API clients and no provider is configured by default. The browser binding (cookie mode) is implemented and tested at the API level, but no end-to-end browser flow (provider redirect → web page → callback) has been built or verified. Whoever adds it must: land the provider redirect on a web-app page (not on the API), post the callback from that page with `X-GuildDesk-Auth: cookie`, and check the flow in a real browser.
- **PKCE is implemented but off.** It is enabled per provider (`OAUTH_DISCORD_PKCE=s256`) only after the provider has been shown to refuse a wrong or missing verifier. PKCE verification for Discord: _not yet run_ (record the date and result here).
- **GitGuardian incident 42871909 is open** until every environment has been checked with the procedure in `docs/security/gitguardian-incident-42871909.md`.
