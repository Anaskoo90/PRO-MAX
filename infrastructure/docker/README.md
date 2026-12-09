# Local Docker runtime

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
- The credentials are well-known development values. They can be overridden with the
  environment variables `POSTGRES_PASSWORD`, `RABBITMQ_USER`, `RABBITMQ_PASSWORD`,
  `MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD`. The defaults are unchanged so existing
  local volumes and `services/platform/.env` files keep working. Changing
  `POSTGRES_PASSWORD` or the MinIO credentials does not change them inside a volume
  that already exists.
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

