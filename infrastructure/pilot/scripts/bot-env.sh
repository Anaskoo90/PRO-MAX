#!/bin/sh
# Starts the Discord bot with the pilot's staging settings. The bot token comes from
# bot-token.txt (typed by the owner, mounted by Compose as the file secret bot_token); this
# script never prints it. Usage: bot-env.sh <command> [args...]
set -eu
P="${PILOT_ROOT:-/pilot}"
TOKEN_FILE="${PILOT_BOT_TOKEN_FILE:-/run/secrets/bot_token}"

if [ ! -r "$P/bot/service_secret" ]; then
  echo "bot-env: cannot read the bot service secret (was pilot-init run?)" >&2
  exit 1
fi
if [ ! -s "$P/public/url" ]; then
  echo "bot-env: the public URL is missing (tunnel-url has not finished)" >&2
  exit 1
fi

if [ ! -r "$TOKEN_FILE" ]; then
  echo "bot-env: cannot read bot-token.txt (see the guide: the file must exist and be readable)" >&2
  exit 1
fi
# Notepad may add a byte-order mark, a Windows line ending or spaces: keep only the token.
DISCORD_BOT_TOKEN="$(sed '1s/^\xEF\xBB\xBF//' "$TOKEN_FILE" | tr -d '\r\n\t ')"
if [ -z "$DISCORD_BOT_TOKEN" ]; then
  echo "bot-env: bot-token.txt is empty" >&2
  exit 1
fi
export DISCORD_BOT_TOKEN

export ENVIRONMENT=staging
export API_URL="$(cat "$P/public/url")"
export PLATFORM_SERVICE_SECRET="$(cat "$P/bot/service_secret")"
# An empty guild id means "register commands globally": drop it instead of failing.
if [ -z "${DISCORD_GUILD_ID:-}" ]; then
  unset DISCORD_GUILD_ID
fi

exec "$@"
