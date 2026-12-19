# GuildDesk MVP runbook

How the MVP's moving parts fit together, how to onboard a community, and what to do when something
breaks. Everything here describes the code on the `feat/mvp-completion` branch; deployment-specific
values (hosts, secrets) live in the environment's secret manager, never in this file.

Before the first staging or production deploy, the pre-deployment checks in
`docs/operations/security-hardening-rollout.md` and the M1 checks (existing secrets against the
strength rules, and the incident 42871909 field-key checker in
`docs/security/gitguardian-incident-42871909.md`) must pass in that environment.

## Components

| Component | What it does | Runs as |
| --- | --- | --- |
| API (`services/platform`) | All business rules, authorization, audit log, storage | FastAPI, `uvicorn app.main:app` |
| Migrations | Schema changes; refuses to report success unless security invariants hold | `alembic upgrade head` (Compose service `migrate`) |
| Web app (`apps/web`) | Sign-up, invitations, members, roles, Discord linking, tickets and conversations | Static build (`pnpm --filter web build`) behind the API's origin or `VITE_API_BASE_URL` |
| Discord bot (`discord_bot`) | Setup commands, ticket panel, ticket channels, claim/transfer/close, message and attachment archiving | `python -m discord_bot.bot` |
| PostgreSQL, Redis, RabbitMQ | Data; rate limits and sessions; outbox events | Managed services in staging/production |

The bot talks to the API only over HTTP with its service secret (`X-GuildDesk-Bot-Secret`). The web
app talks to the API with a short-lived access token in memory and a refresh cookie.

## Onboarding a community (the MVP journey)

1. **Sign up** at `/signup`: organization name, sign-in name (slug), owner name, email, password.
   The owner gets a verification email (link to `/verify-email`) and must verify before signing in.
   Sign-ups are rate-limited: 5 per IP per hour, 3 per email per day.
2. **Link Discord** at `/discord`: *Create setup code* shows a one-time code (15-minute expiry) and
   a link that adds the bot to a server. In the server, someone with *Manage Server* runs
   `/guilddesk-setup` with the code. `/guilddesk-status` confirms the link.
3. **Configure tickets** in Discord: `/ticket-category-create` (name, channel category, staff role),
   then `/ticket-panel-post` in the channel where members should open tickets. Categories can be
   renamed, deactivated and reactivated later at `/discord`; a deactivated category refuses new
   tickets immediately (re-post the panel to remove its button).
4. **Handle tickets** in Discord: a member presses a panel button and describes the problem; the bot
   opens a private channel with Claim, Unclaim, Transfer and Close buttons, usable by the category's
   staff role. Two staff pressing Claim at once produce exactly one claim.
5. **Read conversations** at `/tickets` → a ticket: status, opener, claimer, the full archived
   conversation in order, and attachments (downloaded with the reader's own permissions).
6. **Invite teammates** at `/invitations` (default role: `member`). The email links to
   `/accept-invitation`, where the invitee sets a name and password.

Web-side claim, transfer and close are not offered in this version: Discord is where ticket actions
happen, because the bot has no feed of web-side changes yet.

## Message and attachment archiving

- Every human message in a ticket channel is sent to the API as it arrives. Transient failures (API
  unreachable, 5xx, 429) are retried three times with backoff (0.5 s, 1 s, 2 s).
- Anything still missing is recovered by **backfill**: on bot start, after a gateway resume, and every
  5 minutes, the bot asks the API for each open ticket's newest archived message
  (`GET /api/v1/discord/guilds/{guild_id}/active-tickets`, 200 tickets per page until every open
  ticket is listed) and re-reads the channel from 6 hours before it up to the present, however many
  messages that is. For each page of 100 messages it asks which IDs are already archived
  (`POST /api/v1/discord/tickets/by-channel/{channel_id}/archived`), so requests stay small and only
  real gaps are replayed. If that check fails, the page waits for the next pass. Replays are idempotent: each Discord message and attachment
  ID is stored at most once. Replayed messages keep Discord's send time, bounded to the ticket's
  lifetime.
- So after an API or bot outage, the transcript is complete within 5 minutes of both being up again.
  Messages sent to a ticket after it was closed are not archived (closed tickets refuse new messages).
- Attachments larger than 25 MB are not archived (logged as `ticket_attachment_size_rejected`).
- Logs carry IDs and outcomes only, never message text, attachment bytes or secrets. Useful events:
  `ticket_message_archive_failed` (with `retryable`), `ticket_attachment_archive_failed`,
  `ticket_backfill_replayed` (count), `ticket_backfill_checkpoint_failed`, `ticket_backfill_page_check_failed`.

**Bot requirement:** the bot application needs the privileged *Message Content* intent enabled in the
Discord developer portal; without it message bodies arrive empty and nothing is archived.

## Backups and restore

Scripts in `scripts/ops/` (bash, PostgreSQL client 16+):

```bash
# Nightly backup (schedule with the host's job runner; non-zero exit = alert)
BACKUP_DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/guilddesk \
  scripts/ops/backup.sh /secure/backups

# Restore drill into a NEW, empty database (never overwrites; refuses a non-empty target)
TARGET_DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/guilddesk_restore_check \
SOURCE_DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/guilddesk_staging_copy \
  scripts/ops/restore-verify.sh /secure/backups/guilddesk-YYYYMMDDTHHMMSSZ.dump
```

- `backup.sh` writes a custom-format dump, a `.sha256` and a `.manifest` (migration revision and
  table list), owner-readable only (the dump contains personal data). Passwords go to the client
  tools through `PGPASSWORD` only, never on a command line, and are never printed.
- `restore-verify.sh` checks the checksum, restores, and compares the revision and table set with
  the manifest. With `SOURCE_DATABASE_URL` it also compares every table's row count; use that against
  a quiet source (a staging copy), since a live database changes after the backup.
- Attachments live in object storage (S3/MinIO in Compose), not in the database dump: back up the
  bucket with the provider's versioning or replication, and restore it alongside the database.
- Automated proof: `services/platform/tests/ops/test_backup_restore.py` backs up the test database,
  restores it into a fresh one and verifies it, refuses a non-empty target, and catches a tampered
  dump.

Recommended targets for the pilot (to be confirmed with the owner): nightly backups kept 14 days, a
restore drill at least every 30 days and before each production release.

## Rollback

- **Code:** redeploy the previous release. CI builds the API and bot Docker images on every PR and push to `main` but does not publish them yet; until a registry is set up, a release is rebuilt from its commit SHA.
- **Database:** migrations are forward-only in practice; the MVP adds no migration beyond `0020`. If a
  later release adds one, roll back by restoring the pre-release backup into a new database and
  switching the connection, after a restore drill.
- **Bot:** stopping the bot loses nothing: messages sent meanwhile are recovered by backfill when it
  restarts, as long as their ticket is still open.

## Rotating the bot service secret

The API and the bot share one secret (`GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET` on the API,
`PLATFORM_SERVICE_SECRET` on the bot). To replace it without the bot going offline:

1. Generate a new random secret. On the API, set it as `GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET`
   and move the old one to `GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET_PREVIOUS`; restart the API.
   It now accepts both, and logs `bot_secret_previous_used` whenever the old one is presented.
2. Give the bot the new secret and restart it.
3. Once the API logs no more `bot_secret_previous_used`, remove `..._PREVIOUS` and restart the API.
   After a suspected leak, do step 3 as soon as the bot runs on the new secret.

## Incidents

| Symptom | First checks |
| --- | --- |
| Web app shows "Couldn't reach the GuildDesk API" | API health at `/health/ready`; CORS origin list; the API's logs by correlation ID |
| Tickets are created but conversations stay empty | Bot logs for `ticket_message_archive_failed`; the Message Content intent; the bot's service secret matches the API's |
| A server cannot be linked | The setup code expired (15 min) or was used; the person running `/guilddesk-setup` lacks *Manage Server* |
| Sign-ups refused with "Too many sign-up attempts" | The registration rate limit; Redis reachable |
| Migrations refuse to finish | Read the invariant named in the error; never stamp past it |
| "Server errors" on the dashboard, or the "server is failing requests" email | API logs for `unhandled_exception` with the correlation id; `ticket_system.server_errors` lists each error's type and route (no request content), kept 30 days |

Security incidents (leaked secret, suspected account takeover) follow
`docs/operations/security-hardening-rollout.md` and the GitGuardian incident record format.
