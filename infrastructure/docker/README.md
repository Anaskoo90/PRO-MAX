# Local Docker runtime

## One-time setup: the local RabbitMQ password

Compose needs `RABBITMQ_PASSWORD` in `infrastructure/docker/.env`. That file is not
committed (`.gitignore` excludes `.env`), and there is no fallback: without it every
`docker compose` command stops with "required variable RABBITMQ_PASSWORD is missing a
value". Create it once, from the repository root:

```powershell
$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
Set-Content -Path infrastructure\docker\.env -Encoding ascii -Value ("RABBITMQ_PASSWORD=" + (($b | ForEach-Object { $_.ToString('x2') }) -join ''))
```

(bash: `printf 'RABBITMQ_PASSWORD=%s\n' "$(openssl rand -hex 32)" > infrastructure/docker/.env`.)
`infrastructure/docker/.env.example` shows the format. Running the command again
replaces the password; RabbitMQ keeps no volume, so the next `up` simply uses the new one.

RabbitMQ then creates the user `guilddesk_local` with that password **instead of** its
default `guest` account, and the API connects as `guilddesk_local`. If you run the API
outside Docker against this broker, set in `services/platform/.env`:
`RABBITMQ_URL=amqp://guilddesk_local:<the same password>@localhost:5672/`
(an older `.env` with `guest:guest` no longer connects).

## Start

From the repository root:

```powershell
docker compose -f infrastructure/docker/docker-compose.yml up --build -d
docker compose -f infrastructure/docker/docker-compose.yml ps
```

The migration container must exit successfully before the API starts. Swagger
is then available at <http://localhost:8000/docs>, and Mailpit at
<http://localhost:8025>.

## Local development only

This Compose file is **not a production deployment configuration**.

- Every published port (Postgres 5432, Redis 6379, RabbitMQ 5672 and 15672, MinIO,
  Mailpit, the API) is bound to `127.0.0.1`, so none of them is reachable from other
  machines. Do not remove the `127.0.0.1:` prefixes.
- RabbitMQ has no default credentials here (see the one-time setup above).
- The Postgres and MinIO credentials are well-known development values. They can be
  overridden with `POSTGRES_PASSWORD`, `MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD`. The
  defaults are unchanged so existing local volumes keep working: changing them does not
  change the credentials inside a volume that already exists.
- With `ENVIRONMENT=staging` or `production` the API refuses to start with these
  values: it requires TLS and real credentials for Postgres, Redis and RabbitMQ
  (see `docs/operations/security-hardening-rollout.md`).
- A deployment needs its own definition: the database, Redis and RabbitMQ on a
  private network with TLS, and independent secrets from a secret manager.

The Discord bot is an optional profile because it requires credentials from
the Discord Developer Portal:

```powershell
$env:DISCORD_BOT_TOKEN = "..."
$env:DISCORD_APPLICATION_ID = "..."
docker compose -f infrastructure/docker/docker-compose.yml --profile bot up --build -d
```

## Running the API behind a reverse proxy

The API container runs uvicorn with `--no-proxy-headers`, so `X-Forwarded-For` is
ignored unless the TCP peer is listed in `TRUSTED_PROXY_CIDRS`
(`services/platform/app/platform_core/api/client_ip.py`). Keep it that way: enabling
uvicorn's own proxy-header handling would rewrite the peer address before the
application can check it.

- List only the proxies' own addresses, for example
  `TRUSTED_PROXY_CIDRS=["172.18.0.5"]` for an nginx container with a fixed address on
  the compose network. Do not list the whole Docker network (`172.18.0.0/16`) or
  `10.0.0.0/8`: every container and host inside it could then claim any client IP.
- Give the proxy a fixed address (`ipv4_address` in compose, a static IP or a
  dedicated subnet for the load balancer) rather than widening the trusted range.
- Make sure only the proxy can reach the API port.
- The proxy must append the client address to `X-Forwarded-For`
  (`proxy_add_x_forwarded_for` in nginx), never pass through a client-supplied value
  as the last element.

