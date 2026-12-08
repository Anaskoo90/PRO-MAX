# Local Docker runtime

From the repository root:

```powershell
docker compose -f infrastructure/docker/docker-compose.yml up --build -d
docker compose -f infrastructure/docker/docker-compose.yml ps
```

The migration container must exit successfully before the API starts. Swagger
is then available at <http://localhost:8000/docs>, and Mailpit at
<http://localhost:8025>.

The values in this Compose file are development-only. Deployed environments
must provide independent secrets through their secret manager.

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

