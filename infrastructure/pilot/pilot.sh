#!/usr/bin/env bash
# GuildDesk local pilot. Usage: ./pilot.sh start | stop | status | url | check | demo | logs [service]
# (start [service...] starts only those services and what they need; CI uses it.)
# Guide (Arabic): docs/operations/local-pilot.ar.md. Never prints a secret.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
compose() { docker compose --env-file pilot.env "$@"; }

die() { echo "ERROR: $*" >&2; exit 1; }

preflight() {
  command -v docker >/dev/null || die "Docker is not installed (see the guide, step 1)."
  docker info >/dev/null 2>&1 || die "Docker is not running. Start Docker Desktop and try again."
  docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing."

  if [[ ! -f pilot.env ]]; then
    cp pilot.env.example pilot.env
    die "Created pilot.env. Put your Discord Application ID in it, then run start again."
  fi
  local app_id
  app_id="$(sed -n 's/^DISCORD_APPLICATION_ID=\([0-9]*\)[[:space:]]*$/\1/p' pilot.env | head -n1)"
  [[ ${#app_id} -ge 17 ]] || die "pilot.env: DISCORD_APPLICATION_ID must be the numeric Application ID."

  if [[ ! -f bot-token.txt ]]; then
    : > bot-token.txt
    chmod 600 bot-token.txt
    die "Created an empty bot-token.txt. Paste the bot token into it yourself (guide, step 4)."
  fi
  local length
  length="$(tr -d '\r\n\t ' < bot-token.txt | wc -c | tr -d ' ')"
  [[ $length -ge 50 ]] || die "bot-token.txt looks empty or too short. Paste the full bot token."
  # The bot container runs as a different user and reads this file through a bind mount.
  chmod 644 bot-token.txt
}

wait_for_api() {
  echo "Waiting for the API to become healthy (first start builds images: allow 5-15 minutes)..."
  local i state
  for i in $(seq 1 180); do
    state="$(docker inspect -f '{{.State.Health.Status}}' "$(compose ps -q api)" 2>/dev/null || true)"
    [[ $state == healthy ]] && return 0
    sleep 5
  done
  die "The API did not become healthy. Run: ./pilot.sh logs api"
}

public_url() { compose exec -T api cat /pilot/public/url; }

start() {
  preflight
  # Stop the previous run (data volumes are kept): a Quick Tunnel gets a new address on every
  # start, and the API must be started with the address of the current one.
  compose down --remove-orphans >/dev/null 2>&1 || true
  compose up -d --build "$@"
  wait_for_api
  local url
  url="$(public_url)"
  echo
  echo "M1 check 1/2: the API started with staging settings and /health/ready passed."
  echo -n "M1 check 2/2: field-key checker says: "
  compose exec -T api /bin/sh /pilot-bin/app-env.sh python /pilot-bin/field_key_check.py env
  echo
  echo "GuildDesk pilot is running at: $url"
  echo "Mailbox for emails the pilot sends: http://127.0.0.1:8025 (this PC only)"
  echo "Full check: ./pilot.sh check     Stop: ./pilot.sh stop"
}

backup() {
  # A copy of the whole database in backups/guilddesk-<date>.dump (PostgreSQL custom format),
  # checked readable before it is kept. Keep the file private: it holds all the pilot's data.
  # Prints the file's path.
  mkdir -p "$HERE/backups"
  local target entries
  target="$HERE/backups/guilddesk-$(date +%Y%m%d-%H%M%S).dump"
  compose exec -T postgres pg_dump -U guilddesk -d guilddesk -Fc -f /tmp/guilddesk.dump
  entries=$(compose exec -T postgres pg_restore -l /tmp/guilddesk.dump | wc -l)
  if [ "$entries" -lt 10 ]; then
    compose exec -T postgres rm -f /tmp/guilddesk.dump
    echo "ERROR: the backup looks empty ($entries entries); nothing was kept." >&2; exit 1
  fi
  compose cp postgres:/tmp/guilddesk.dump "$target"
  compose exec -T postgres rm -f /tmp/guilddesk.dump
  echo "Backup saved: $target ($(du -k "$target" | cut -f1) KB, $entries entries checked)" >&2
  echo "$target"
}

case "${1:-}" in
  start) shift; start "$@" ;;
  stop) compose down ;;
  status) compose ps ;;
  url) public_url; echo ;;
  check) compose exec -T api /bin/sh /pilot-bin/app-env.sh python /pilot-bin/pilot_selfcheck.py ;;
  logs) shift; compose logs --tail 200 "$@" ;;
  demo)
    # Demo companies, people and tasks through the API. The password is read without echo and
    # passed to the script's environment only.
    printf "Password for every demo account (not shown): "; stty -echo; read -r DEMO_PASSWORD; stty echo; echo
    printf "Type it again: "; stty -echo; read -r again; stty echo; echo
    [ "$DEMO_PASSWORD" = "$again" ] || { echo "ERROR: the two passwords differ."; exit 1; }
    export DEMO_PASSWORD
    compose exec -T -e DEMO_PASSWORD api python /pilot-bin/demo_seed.py ;;
  backup) backup >/dev/null ;;
  restore)
    # Replaces ALL the pilot's data with a backup made by "backup" (see pilot.ps1 for the steps).
    source="${2:-}"
    [ -n "$source" ] && [ -f "$source" ] || { echo "Usage: $0 restore backups/guilddesk-<date>.dump"; exit 2; }
    compose cp "$source" postgres:/tmp/restore.dump
    trap 'compose exec -T postgres rm -f /tmp/restore.dump >/dev/null 2>&1 || true' EXIT
    entries=$(compose exec -T postgres pg_restore -l /tmp/restore.dump | wc -l)
    [ "$entries" -ge 10 ] || { echo "ERROR: that file doesn't look like a GuildDesk backup ($entries entries). Nothing changed."; exit 1; }
    echo "This replaces ALL the pilot's current data with: $source ($entries entries)."
    printf "Type RESTORE to go ahead (anything else cancels): "; read -r answer
    [ "$answer" = "RESTORE" ] || { echo "Cancelled. Nothing changed."; exit 1; }
    echo "Current data saved first: $(backup)"
    compose stop api discord-bot web
    compose exec -T postgres dropdb -U guilddesk --if-exists --force guilddesk
    compose exec -T postgres createdb -U guilddesk -O guilddesk guilddesk
    compose exec -T postgres pg_restore -U guilddesk -d guilddesk --no-owner --exit-on-error /tmp/restore.dump
    echo "Restored. Starting the pilot again..."
    start ;;
  *) echo "Usage: $0 start | stop | status | url | check | demo | backup | restore <file> | logs [service]"; exit 2 ;;
esac
