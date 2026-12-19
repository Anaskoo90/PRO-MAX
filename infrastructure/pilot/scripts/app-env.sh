#!/bin/sh
# Starts a platform process (API or migrations) with the pilot's staging settings.
# Secrets are read from files in the pilot_secrets volume into this process's environment
# only: they never appear in Compose files, `docker compose config`, or logs.
# Usage: app-env.sh <command> [args...]
set -eu

P="${PILOT_ROOT:-/pilot}"
S="$P/app"
secret() {
  if [ ! -r "$S/$1" ]; then
    echo "app-env: cannot read the pilot secret '$1' (was pilot-init run?)" >&2
    exit 1
  fi
  cat "$S/$1"
}

if [ ! -s "$P/public/url" ]; then
  echo "app-env: the public URL is missing (tunnel-url has not finished)" >&2
  exit 1
fi
PUBLIC_URL="$(cat "$P/public/url")"
case "$PUBLIC_URL" in
  https://*) ;;
  *) echo "app-env: the public URL must start with https://" >&2; exit 1 ;;
esac

export ENVIRONMENT=staging
export DATABASE_URL="postgresql+asyncpg://guilddesk:$(secret postgres_password)@postgres:5432/guilddesk?ssl=verify-full"
export PGSSLROOTCERT="$P/ca/ca.crt"
export REDIS_URL="rediss://:$(secret redis_password)@redis:6379/0"
export RABBITMQ_URL="amqps://guilddesk_pilot:$(secret rabbitmq_password)@rabbitmq:5671/"
export S3_ACCESS_KEY="$(secret s3_access_key)"
export S3_SECRET_KEY="$(secret s3_secret_key)"
export GUILDDESK_SECRET_JWT_SIGNING_KEY="$(secret jwt_signing_key)"
export GUILDDESK_SECRET_TOKEN_HASH_PEPPER="$(secret token_hash_pepper)"
export GUILDDESK_SECRET_FIELD_ENCRYPTION_KEY="$(secret field_encryption_key)"
export GUILDDESK_SECRET_DISCORD_BOT_SERVICE_SECRET="$(secret discord_bot_service_secret)"
# A real mail service (`pilot email`): its password is a file secret, empty until then.
if [ -s /run/secrets/smtp_password ] && [ -n "${PILOT_SMTP_USERNAME:-}" ]; then
  export SMTP_USERNAME="$PILOT_SMTP_USERNAME"
  SMTP_PASSWORD="$(cat /run/secrets/smtp_password)"
  export SMTP_PASSWORD
fi
unset PILOT_SMTP_USERNAME
export WEB_APP_BASE_URL="$PUBLIC_URL"
export CORS_ALLOWED_ORIGINS="[\"$PUBLIC_URL\"]"

# Trust the pilot's local CA (Redis, RabbitMQ, SMTP and S3 clients) on top of the system
# roots, so outside HTTPS such as Discord keeps working.
BUNDLE=/tmp/pilot-ca-bundle.crt
if [ -r /etc/ssl/certs/ca-certificates.crt ]; then
  cat /etc/ssl/certs/ca-certificates.crt "$P/ca/ca.crt" > "$BUNDLE"
else
  cat "$P/ca/ca.crt" > "$BUNDLE"
fi
export SSL_CERT_FILE="$BUNDLE"
export AWS_CA_BUNDLE="$BUNDLE"

exec "$@"
