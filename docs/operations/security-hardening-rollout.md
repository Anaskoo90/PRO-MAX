# Rollout: security hardening on `main` (PRs #3, #8, #10 and the production-readiness fixes)

Applies to `main` from `3b5897b` onward: PR #3 (P0 fixes, C1–C13, M1–M4, F1–F4), PR #8 (account settings and recovery), PR #10 (sign-in limits, audit events, registration limits) and branch `fix/production-readiness-hardening` (connection security, `/health`, API docs, Compose). Migrations: **0016, 0017, 0018, 0019, 0020**.

Every requirement below is marked:

- **[Enforced]**: checked by the application at startup or at runtime, and covered by automated tests. A wrong value stops the app or refuses the request.
- **[Infrastructure]**: depends on the environment the app runs in. Automated tests cannot prove it; it must be checked in staging and again in production.

Passing tests do not prove a deployment is secure. Every [Infrastructure] item needs a person to check it on the real environment.

## 1. Prerequisites: backup, restore and rollback

Do not start the deploy until all of these are true.

- **[Infrastructure] Backups.** Automated, encrypted backups with point-in-time recovery (WAL archiving or the managed equivalent) are running, and a fresh snapshot is taken immediately before the deploy. The S3/MinIO bucket is versioned and backed up.
- **[Infrastructure] Tested restore.** At least one full restore into an empty staging database has been done and timed, and the restored application has started and served a login. Record the date, the duration and the RPO/RTO the result supports.
- **[Infrastructure] Rehearsal.** The deploy, including all five migrations, has been run in staging on a copy of production-sized data and timed. One rollback (section 3) has also been rehearsed there.
- **[Infrastructure] Rollback owner.** One named person decides whether to roll back, and knows the commands in section 3.
- **Pre-migration checks** (run against production; each must return no rows, or be reviewed):
  - duplicate refresh-token hashes (0016 refuses to run if any exist):
    `SELECT refresh_token_hash, count(*) FROM identity.sessions GROUP BY 1 HAVING count(*) > 1;`
  - inconsistent approval rows (0017 refuses to run if any exist):
    `SELECT count(*) FROM workflow_engine.workflow_approval_requests WHERE NOT ((status = 'pending' AND decided_by IS NULL AND decided_at IS NULL) OR (status <> 'pending' AND decided_by IS NOT NULL AND decided_at IS NOT NULL));`
  - historical self-approvals (0019 does not refuse them; it leaves its CHECK unvalidated, enforces it for new rows and prints the count). Review them:
    `SELECT id, requested_by, decided_at FROM workflow_engine.workflow_approval_requests WHERE status = 'approved' AND decided_by = requested_by;`
  - the size of `identity.sessions`: 0016's backfill and `CONCURRENTLY` index builds take time proportional to it (measured: 3 M rows in about 90 s).
- **Field-encryption key check** in every environment, using the procedure in `docs/security/gitguardian-incident-42871909.md`. If the check says `TEST-VALUE`, plan a key rotation before deploying. Never replace the key to fix a `NON-CANONICAL` result.

## 2. Configuration

### 2.1 Enforced at startup [Enforced]

In staging and production the API, the migrations and the CLIs refuse to start if any of these is wrong. Error messages name the setting and the problem, never the value. The Discord bot checks its own settings the same way: `ENVIRONMENT`, `DISCORD_APPLICATION_ID`, a `PLATFORM_SERVICE_SECRET` that passes the generated-secret rules below, a `DISCORD_BOT_TOKEN` of at least 32 characters that is not published in this repository, and an HTTPS `API_URL`.

**Secrets [Enforced].** The repository is public, so every secret value written anywhere in it (CI, Compose, `.env.example`, code defaults, tests, and every earlier commit) is known to anyone. Staging/production refuse each of them for every secret setting, compared by SHA-256 fingerprint (`app/platform_core/configuration/secret_strength.py`; the bot carries an identical copy). Secrets this deployment generates itself (JWT signing key, token pepper, both sides of the bot service secret) must also look random: at least 32 characters, at least 10 distinct characters, no run of 8 identical characters, not a repeated short unit, and no placeholder words such as `change`, `secret`, `test` or `production`. Generate them with `openssl rand -hex 32` (never refused) or `python -c "import secrets; print(secrets.token_urlsafe(32))"` (about 1 draw in 7,000 contains a placeholder word and is refused: generate another). Third-party credentials (SMTP, S3, OAuth, AI keys, Discord token) are only checked against the published values. Missing generated secrets are refused with "must be set"; local and test keep the documented development values.

| Variable | Requirement in staging/production |
|---|---|
| `ENVIRONMENT` | **Required, no default.** Exactly `staging` or `production`. Without it nothing starts (before, a missing value meant `local` and skipped every check below). |
| `DATABASE_URL` | Certificate verification: `?ssl=verify-full` (recommended: certificate and host name) or `?ssl=verify-ca` (certificate only), exactly in lowercase. `?ssl=require` is refused: asyncpg then verifies only if a CA file happens to be present, and otherwise encrypts without checking who answers. libpq options in the URL (`sslmode`, `sslrootcert`, `sslcert`, `sslkey`, `sslcrl`, `sslpassword`) are refused, because SQLAlchemy passes them to `asyncpg.connect()`, which rejects them. A password of at least 16 characters, not a default or local value. Example: `postgresql+asyncpg://guilddesk_app:<password>@db.internal:5432/guilddesk?ssl=verify-full`. |
| `PGSSLROOTCERT` | **Required for the database CA** (see 2.3). Path of the database server's CA certificate file, as a real process environment variable (not in `.env`: asyncpg reads it from the environment). If unset, `~/.postgresql/root.crt` of the process user is used. The file must exist, be a readable regular file and contain at least one certificate; otherwise startup is refused (the message names the variable, never the path or the contents). |
| `REDIS_URL` | The `rediss://` scheme (TLS, certificate verified) and a password of at least 16 characters. `ssl_cert_reqs` may only be `required`, `ssl_check_hostname` may not switch verification off, and `ssl_*` parameter names must be lowercase (redis-py reads them case-sensitively). Example: `rediss://:<password>@redis.internal:6380/0`. |
| `RABBITMQ_URL` | The `amqps://` scheme, a dedicated user (not `guest`) and a password of at least 16 characters. `no_verify_ssl` may not be set, and TLS parameter names (`no_verify_ssl`, `cafile`, …) must be lowercase (aiormq ignores other spellings). Leaving it unset falls back to the local default, which is refused. Example: `amqps://guilddesk_app:<password>@rabbitmq.internal:5671/`. |
| `GUILDDESK_SECRET_JWT_SIGNING_KEY` | A generated secret (rules above), not published in this repository, different from the pepper. |
| `GUILDDESK_SECRET_TOKEN_HASH_PEPPER` | A generated secret (rules above), not published in this repository. Changing it later invalidates every refresh token, reset link and recovery code. |
| `GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY` | Canonical base64 as `Fernet.generate_key()` writes it, not published in this repository, and random key bytes (at least 20 distinct of 32). The development key and the incident 42871909 test value are refused in any spelling. Non-canonical spellings are refused in every environment. |
| `GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET` | **Required.** A generated secret (rules above), identical to the bot's `PLATFORM_SERVICE_SECRET`. |
| `SMTP_PASSWORD`, `OAUTH_DISCORD_CLIENT_SECRET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `AI_OPENAI_API_KEY`, `AI_ANTHROPIC_API_KEY` | When set: not a value published in this repository. |
| `DISCORD_APPLICATION_ID` | Set (not empty or `0`). |
| `TRUSTED_PROXY_CIDRS` | JSON list of the load balancers' **own** addresses, e.g. `["203.0.113.10"]`; empty if the API is not behind a proxy. Anything wider than /24 (IPv4) or /64 (IPv6) is refused unless `TRUSTED_PROXY_ALLOW_BROAD_NETWORKS=true`; IPv4-mapped ranges and IPv6 zone IDs are always refused. |
| `CORS_ALLOWED_ORIGINS` | Explicit HTTPS origins of the web app; `*` is refused. |
| `WEB_APP_BASE_URL` | HTTPS. The web app and the API must be **same-site** (e.g. `app.example.com` and `api.example.com`). |
| `AUTH_COOKIE_SECURE` | `true`. |
| `AUTH_COOKIE_SAMESITE` | `strict` (default); `lax` only if a same-site top-level navigation flow needs it. |
| `SMTP_HOST`, `SMTP_USE_SSL` / `SMTP_START_TLS` | A host, and SSL or STARTTLS. |
| `STORAGE_BACKEND`, `S3_BUCKET`, `S3_ENDPOINT_URL` | `s3`, a bucket, and an HTTPS endpoint if one is set. |
| `API_DOCS_ENABLED` | Unset (the default) turns `/docs`, `/redoc` and `/openapi.json` off in staging/production. `true` publishes the whole API surface: only behind access control. |
| `OAUTH_DISCORD_PKCE` | `off` (default). `s256` only after `python -m app.identity.verify_oauth_pkce discord` has passed against a staging Discord application (`docs/api/oauth-flow-binding.md`). |

Other defaults: `SESSION_CLEANUP_*` enabled, every 3600 s, batches of 500, at most 200 batches per run, 30 days retention. Bot: `DISCORD_CLEANUP_STALE_GLOBAL_COMMANDS=true`; `DISCORD_GUILD_ID` is ignored. Uvicorn must keep `--no-proxy-headers` (the image does).

### 2.2 Infrastructure requirements [Infrastructure]

The startup checks prove the configuration *asks* for TLS and credentials. They cannot prove the network is private, that certificates are valid, or who else can reach a service.

- Postgres, Redis and RabbitMQ are on a private network with no public ports. Valid certificates are issued for the names used in the URLs. The application's database role is not a superuser.
- **Redis** is dedicated to GuildDesk (or a dedicated database), with `maxmemory-policy noeviction` and high availability. Sign-in, account recovery and registration count attempts there and **fail closed**: if Redis is unreachable, those requests fail instead of skipping the limits.
- The API port is reachable only from the reverse proxy, and the proxy has a fixed address that matches `TRUSTED_PROXY_CIDRS`. The proxy must append the client address to `X-Forwarded-For` (`proxy_add_x_forwarded_for` in nginx).
- The proxy terminates TLS with a valid certificate and sets HSTS, a strict Content-Security-Policy for the web app, `X-Content-Type-Options: nosniff` and `Referrer-Policy`.
- `/health` is not exposed publicly (it is safe if it is: names and statuses only). `/health/live` and `/health/ready` are reachable by the orchestrator.
- Secrets come from a secret manager, not from files in the image or the repository.
- Containers run as non-root with a read-only root filesystem, all capabilities dropped and no-new-privileges, from images pinned by digest and scanned.
- The S3 bucket is private, encrypted at rest and versioned, and its access key is limited to that bucket.
- SPF, DKIM and DMARC are configured for the sending domain.
- `infrastructure/docker/docker-compose.yml` is for local development only and is not a deployment configuration.

### 2.3 Database CA certificate

asyncpg verifies the database server's certificate only against a CA file you provide: it **never uses the operating system's trusted certificates**. Startup checks that the file is there and loadable [Enforced]; whether it is the right CA for your server is proven only by connecting [Infrastructure].

1. **Get the CA that signed the database server's certificate:** the provider's CA bundle for a managed database (for example the regional or global RDS bundle, or the Cloud SQL server CA), or your own CA for a self-managed server. It is a public certificate, not a secret, but its integrity matters: fetch it over HTTPS from the provider and record its fingerprint.
2. **Mount it read-only** in every container that connects to the database (API, migrations, scheduled jobs and CLIs) and make it readable by the non-root user `guilddesk` (home `/srv/guilddesk`). The read-only root filesystem is fine.
3. **Set `PGSSLROOTCERT`** to its path in the process environment of each of those containers.
4. **Use `ssl=verify-full`** with a host name in `DATABASE_URL` that appears on the server certificate. Use `ssl=verify-ca` only when that is impossible (for example a Cloud SQL instance reached by IP address, whose certificate names the instance): it accepts any certificate issued by that CA, so with a provider CA shared by many customers it does not prove the server is yours.
5. **Connection poolers or proxies** (PgBouncer, a cloud SQL proxy) present their own certificate: the CA and host name must be theirs.
6. **Verify in staging:** the app starts, and `SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid();` returns `t` for the app's connections. A connection with a different CA file must fail with a certificate verification error.

## 3. Migrations (before the new application version)

`alembic upgrade head` from `services/platform`, with the production configuration (the migrations refuse to start without TLS and credentials, like the API). Every step is idempotent: if a run fails (for example a lock timeout after its retries), run it again.

- **0016 (session families).** Catalog-only changes under `lock_timeout = 1s` with retries; batched backfill; three indexes built `CONCURRENTLY`; validation scans hold only SHARE UPDATE EXCLUSIVE (reads and writes continue). The old application version keeps working against the new schema.
- **0017 (approval decisions).** Adds a NOT VALID CHECK, validates it in its own transaction, then creates a trigger. CREATE TRIGGER briefly takes SHARE ROW EXCLUSIVE on `workflow_approval_requests` (writes to that table only, milliseconds).
- **0018 (cleanup index).** One `CREATE INDEX CONCURRENTLY`.
- **0019 (no self-approval).** Adds a NOT VALID CHECK (`decided_by <> requested_by` for approved rows), then validates it if no historical row violates it.
- **0020 (account changes).** Adds an optional `username` column to `identity.users`, with a unique index per organization that ignores case, built `CONCURRENTLY`. Also adds the table of pending email changes. Runs under `lock_timeout = 5s`.
- **Schema check [Enforced].** Every Alembic run ends by verifying that every index, constraint and trigger of the revision it stamped exists and is valid. If one is missing (for example after an interrupted run), it stops and names the objects and the repair. Each migration runs in its own transaction, so a failure leaves the version at the last migration that completed.
- **Offline mode** (`--sql`) emits plain statements in one transaction and is **not** online-safe. Use it only in a maintenance window.

**Rollback.** Roll back the application **first**: the new code needs the new columns. Then:

- `alembic downgrade 0019` removes only 0020: the `username` column (any usernames set are lost) and pending email changes.
- `alembic downgrade 0015` removes 0016–0020, without touching any session row.

Each downgrade step is one transaction under a lock timeout. If it fails, nothing of that step is dropped, so it is safe to run again. **Never run `alembic downgrade base` on a database with data: it drops every table.** If a rollback cannot be done cleanly, restore the pre-deploy snapshot (section 1).

## 4. Deploy order

1. **Backend first.** It serves both contracts: cookie mode for the new web build, and the JSON-body refresh token for everything else, including old web builds still open in browsers.
2. **Then the web build.** On first load it moves an old `localStorage` session into the HttpOnly cookie and deletes the stored copy. Users stay signed in.
3. **Discord bot.** On its first `on_ready` it deletes the global copies of its own commands, once every guild it is in has synced its guild copy.

### Expected effects for users

- **Sign-in limits [Enforced]**, counted in Redis before the password is checked, with the same answer for existing and unknown emails:
  - 5 attempts per account and source address per 15 minutes;
  - 50 attempts per account per hour, from all sources together.

  Over either limit, sign-in returns **403** with the message "Too many sign-in attempts. Please try again later." This replaces the old account lock: there is no lock written to the user row.
- **Registration limits [Enforced]:** 5 organization registrations per source address per hour, and 3 per email address per 24 hours.
- **Account-recovery limits [Enforced]:** resend verification, forgot password and Forgot Organization each allow 5 requests per target account per hour, and 30 per source address per hour. The response body is the same whether or not the account exists. Response time can still differ, because the email is sent before the response.
- **New account features:** an optional username; email change, confirmed by a link to the new address, which ends the user's other logins; Forgot Organization, which emails the list of organizations to that address only.
- **Audit log:** account-security and team changes are recorded, with masked email addresses.
- **Sessions:**
  - Changing the password or email, or turning MFA on or off, ends the user's other logins; the login that made the change stays. Each is audited as `other_sessions_revoked_after_<reason>`.
  - A browser that signs in again (or into another account) ends the login held by the old cookie.
  - Logins older than the absolute lifetime (7 days, or 90 with remember-me, counted from the login) end at their next refresh.
  - MFA challenges issued before the deploy are refused (they lack the new claim; 5-minute lifetime).
- **Workflows:**
  - Self-approval is refused (403 `FORBIDDEN`). The requester can still withdraw by rejecting.
  - Requesting an approval is refused (409 `CONFLICT`, rule `no_independent_approver`) when no other active member could decide it.
- **OAuth:**
  - `/authorize` returns a `binding` (in cookie mode, the HttpOnly cookie `__Secure-gd_oauth`), and the callback must present it.
  - Flows started before the deploy fail once and must be restarted.
  - **Breaking for API clients:** see `docs/api/oauth-flow-binding.md`.
- **Operations:**
  - `/docs`, `/redoc` and `/openapi.json` return 404 in staging/production unless `API_DOCS_ENABLED=true`.
  - `/health` returns only `{"status", "checks": [{"name", "status"}]}`. Failure details are logged as `dependency_check_unhealthy`.

## 5. After the deploy

**Logs to watch** (alert on these):

- `session_cleanup_completed` (hourly) and any `session_cleanup_failed`;
- `session_cleanup_rows_locked`: if it repeats every hour, look for a long-running transaction;
- `refresh_token_reuse_detected`: each one is a possible stolen token;
- `dependency_check_unhealthy`: names the dependency and the error, server-side only;
- a sudden rise in sign-in or recovery throttling, which can mean an attack, or a wrong `TRUSTED_PROXY_CIDRS` that puts every user behind one address;
- `stale_global_commands_removed` (bot, once) and any `stale_global_command_cleanup_failed`.

**Session cleanup** can also run on demand or from cron: `python -m app.identity.cleanup_sessions` (JSON report, exit 1 on failure). Running it on several replicas is safe.

**Check in a real browser [Infrastructure]:**

- DevTools → Application → Cookies shows `__Secure-gd_refresh` (HttpOnly, Secure, Strict, path `/api/v1/auth`).
- Local Storage holds no `guilddesk.auth.session`.
- A reload keeps you signed in, and logout removes the cookie.
- A sixth wrong password within 15 minutes is refused, while the correct password still works from a different network.

**Check the infrastructure [Infrastructure]:**

- Session records and audit entries show real client IPs, not the load balancer's.
- An `X-Forwarded-For` header sent directly from outside is ignored.
- From outside the private network, Postgres, Redis, RabbitMQ and the API port cannot be reached.
- The application's database connections use TLS with the expected CA (section 2.3, step 6).
- `/docs` and `/openapi.json` return 404.

## 6. Known limitations

- **No browser OAuth flow exists yet.** The OAuth endpoints are reachable only by API clients, and no provider is configured by default. The browser binding is implemented and tested at the API level, but no end-to-end browser flow has been built or verified.
- **PKCE is implemented but off.** Enable it per provider only after the provider has been shown to refuse a wrong or missing verifier. PKCE verification for Discord: _not yet run_ (record the date and result here).
- **Key rotation is manual and disruptive.**
  - There is one field-encryption key, with no re-encryption job.
  - There is one JWT key without key IDs: rotating it signs everyone out within 15 minutes.
  - Rotating the pepper invalidates every refresh token, reset link and recovery code.
- **Audit logs are not tamper-proof.** The application's database role can modify them. Revoke UPDATE and DELETE on audit tables from that role, or export them to append-only storage.
- **Field-encryption key check (incident 42871909).** Record the result for each environment here: _staging: not yet checked; production: not yet checked_.
