# Staging: setting up the first hosted environment

Staging is where GuildDesk is proven before a pilot community uses it: the same images and
configuration as production, with test data and a test Discord server. Nothing here deploys
anything by itself; every step that needs an account, a secret or a decision is marked
**[Owner]**.

Tracked in GitHub: #23 (staging and M1) and #22 (live Discord test), in the **Pilot** milestone.
Deploy only after PR #16 is merged: it holds the sign-up, invitation, Discord and ticket pages
and the E2E journey this guide uses.

## 1. What runs

```
browser ── HTTPS ──> TLS terminator ──> web (nginx :8080) ── /api/ ──> api (:8000)
                     (Caddy, a load                                     │
                      balancer, or the                     discord-bot ─┤ (bot secret)
                      host's proxy)                                     │
                                       PostgreSQL · Redis · RabbitMQ · S3 storage · SMTP
```

| Component | Image or service | Notes |
| --- | --- | --- |
| web | `apps/web/Dockerfile` | Static app plus nginx. Forwards `/api/` to the API on the same origin, sets the security headers. Checked in CI by the **Web image** workflow. |
| api | `services/platform/Dockerfile` | Runs migrations separately (`alembic upgrade head`), then serves on 8000. Keeps `--no-proxy-headers`. |
| discord-bot | `discord_bot/Dockerfile` | Needs the bot token and the shared bot service secret. |
| PostgreSQL, Redis, RabbitMQ | Managed services recommended | Staging enforces TLS with certificate checks on all three (see the rollout doc, section 2.1). Managed services provide that without running your own certificate authority. |
| Object storage | S3-compatible, private bucket | Holds ticket attachments and avatars. Enable versioning: the database backup does not cover it. |
| SMTP | Any provider | Sign-up verification, invitations and password reset depend on it. |

`infrastructure/docker/docker-compose.yml` is for local development only. Its `web` profile
(`docker compose --profile web up`) runs the same web image locally at `http://localhost:8080`,
with the read-only root filesystem it needs in staging: tmpfs mounts on `/etc/nginx/conf.d` (the
config is rendered there at start) and `/tmp`, both owned by the image's nginx user, uid and gid
101. With a root-owned mount nginx starts with no site at all, and its health check fails.

## 2. Decisions and accounts [Owner]

1. **Host.** One small virtual machine running Docker Compose is enough for staging and a first
   pilot, with managed PostgreSQL, Redis and RabbitMQ beside it. A platform that runs containers
   from a Dockerfile works too.
2. **Domain.** One staging name, for example `staging.<your-domain>`, pointing at the host.
3. **Accounts.** Object storage bucket and key limited to that bucket; SMTP credentials; a
   **separate** Discord application for staging (never reuse a production bot).
4. **Where secrets live.** The host's secret store or an env file readable only by the deploy
   user, never in the repository, an image or a chat.

## 3. Configuration

Set everything in `docs/operations/security-hardening-rollout.md`, section 2.1, with
`ENVIRONMENT=staging`. The API refuses to start if a required value is missing or weak, and the
error names the setting, never the value. For this layout in particular:

| Setting | Value for one origin behind the web container |
| --- | --- |
| `WEB_APP_BASE_URL` | `https://staging.<your-domain>` (links in emails) |
| `CORS_ALLOWED_ORIGINS` | `["https://staging.<your-domain>"]` |
| `TRUSTED_PROXY_CIDRS` | Exactly two single addresses (`/32`), never a range: the web container's fixed IP, and the TLS terminator's address **as the web container sees it** (for a proxy on the host, the Docker network's gateway). Give the Compose network a fixed subnet and the web service a fixed IP. See the note below. |
| `AUTH_COOKIE_SECURE` | `true` |
| `GUILDDESK_API_UPSTREAM` (web container) | `http://api:8000`: scheme, host and port only, no path |
| `GUILDDESK_DNS_RESOLVER` (web container) | `127.0.0.11` (Docker's DNS, the default). Elsewhere, the platform's DNS server. |
| `API_URL` (bot) | `https://staging.<your-domain>`. The bot calls `/api/...` through the same origin. |

**Why both addresses, and why no range.** The API takes the client address from
`X-Forwarded-For`, reading from the right and skipping every trusted hop. The chain is browser,
then terminator, then web, so the terminator's address is one of those hops. If only the web
container is trusted, every request appears to come from the terminator. All users then share
one address: one attacker trips the sign-in limits for everyone, and audit records are wrong. A
range is worse: any container inside it (the API, the bot) could claim any client address. The
terminator must append the client to `X-Forwarded-For` (`proxy_add_x_forwarded_for` in nginx;
Caddy does this by default). After the first deploy, sign in once and check the audit log: it
must show your own public address.

Generate each GuildDesk secret with `openssl rand -hex 32`. Generate the field encryption key as
the rollout doc says (Fernet format). The bot's `PLATFORM_SERVICE_SECRET` must equal the API's
`GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET`.

## 4. M1: secret checks before anything is deployed [Owner]

This is a hard gate. No deploy to staging or production happens until both pass **in that
environment**:

1. **Existing-secret pre-check.** Start the API once with the final configuration. It must reach
   `/health/ready`. A refusal at startup names the setting to fix.
2. **Field-key checker (GitGuardian incident 42871909).** Run the checker exactly as written in
   `docs/security/gitguardian-incident-42871909.md`, section "The checker", against the staging
   key. It must print `OK`. Share only that word.

Record both results in issue #23.

## 5. First deploy

1. Check out a tagged commit of `main` on the host.
2. Build the three images, or pull them from a registry, and pin them by digest (the base
   images in the Dockerfiles are tags today: record the digests you deploy).
3. Run the migrations once: `alembic upgrade head` in the API image.
4. Start api, then web, then discord-bot.
5. Put the TLS terminator in front of web only. Add HSTS there. Only the terminator may reach
   web's port 8080: nothing else, and never the internet, or the terminator, HSTS and the
   forwarded-header checks can be bypassed. The API and database ports are never reachable from
   the internet.
6. Smoke test:
   - `https://staging.<your-domain>/healthz` returns `ok`;
   - the sign-in page loads;
   - signing up sends a verification email.
7. Run the E2E journey against staging, pointing it at the staging URLs (`E2E_WEB`, `E2E_API`,
   `E2E_BOT_SECRET`). Use a throwaway organization, never pilot data.
8. Back up and restore: run `scripts/ops/backup.sh`, then `scripts/ops/restore-verify.sh` into a
   new, empty database. Record the time it took.

## 6. Live Discord test [Owner, then engineer]

Use the staging Discord application on a test server with two or three test accounts. The
delivery plan's D1–D13 list is the authority; this checklist covers the same journey. Record
each result with a screenshot or log line in issue #22.

| # | Check | Expected |
| --- | --- | --- |
| 1 | Invite the bot with the link from the web Discord page | Bot joins with the requested permissions |
| 2 | `/guilddesk-setup` with a fresh setup code | Server appears under linked servers on the web |
| 3 | Reuse the same code | Refused (single use) |
| 4 | Create a category on the web, post the panel with `/ticket-panel-post` | Panel shows the category button |
| 5 | A member presses the button | Private ticket channel for the member and staff roles only |
| 6 | Member and staff exchange messages | Every message appears on the web ticket page, in order |
| 7 | Member sends an image | Preview and download work on the web |
| 8 | Two staff press Claim at the same moment | Exactly one claim; the other sees it is taken |
| 9 | Transfer to another staff member, then close | Status and history correct on the web |
| 10 | Stop the API for two minutes while messages are sent, then start it | All messages and attachments appear within one backfill pass (5 minutes) |
| 11 | Restart the bot while a ticket is open | Messages sent during the restart are archived |
| 12 | Deactivate the category, press its old panel button | Refused with a clear message; no channel left behind |
| 13 | Unlink the server on the web | Bot actions for that server are refused |

## 7. Ready-for-pilot gate

All of these, recorded in the Pilot milestone:

- PR #16 merged after independent review;
- `main` protected;
- staging live over HTTPS;
- M1 shows `OK`;
- the live Discord checklist passed;
- a restore drill recorded;
- a privacy notice published.
