#!/usr/bin/env bash
# GuildDesk local pilot. Usage: ./pilot.sh start | stop | status | url | check | demo | logs [service]
#   | backup | restore <file> | backup-schedule [on|off] | email [off | test <address>] | fixed-url [off]
# (start [service...] starts only those services and what they need; CI uses it.)
# Guide (Arabic): docs/operations/local-pilot.ar.md. Never prints a secret.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
has_text() { [[ -f $1 ]] && [[ -n "$(tr -d '\r\n\t ' < "$1")" ]]; }
compose() {
  local files=(-f compose.yml)
  # Your own Cloudflare tunnel (fixed-url) instead of the free Quick Tunnel.
  if has_text tunnel-token.txt; then files+=(-f compose.fixed-url.yml); fi
  docker compose --env-file pilot.env "${files[@]}" "$@"
}
env_value() { [[ -f pilot.env ]] && sed -n "s/^$1=//p" pilot.env | tail -n1 | tr -d '\r' || true; }
set_env() {  # set_env NAME value | set_env NAME  (removes)
  local name=$1 tmp
  tmp="$(mktemp)"
  { grep -v "^$name=" pilot.env 2>/dev/null || true; if [[ $# -ge 2 ]]; then echo "$name=$2"; fi; } > "$tmp"
  mv "$tmp" pilot.env
}
read_secret() { local value; printf "%s" "$1" >&2; stty -echo 2>/dev/null || true; read -r value; stty echo 2>/dev/null || true; echo >&2; printf "%s" "$value"; }
write_secret() { umask 077; printf "%s" "$2" > "$1"; chmod 644 "$1"; }  # the containers' users read it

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
  # Empty until `email`: the API then uses the local Mailpit inbox.
  [[ -f smtp-password.txt ]] || write_secret smtp-password.txt ""
  if has_text tunnel-token.txt && [[ -z "$(env_value PILOT_PUBLIC_URL)" ]]; then
    die "tunnel-token.txt is set but pilot.env has no PILOT_PUBLIC_URL. Run: ./pilot.sh fixed-url"
  fi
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
  if [[ -n "$(env_value PILOT_SMTP_HOST)" ]]; then echo "Emails go out through $(env_value PILOT_SMTP_HOST). Test: ./pilot.sh email test you@example.com"
  else echo "Emails land in the local inbox http://127.0.0.1:8025 (this PC only). Real emails: ./pilot.sh email"; fi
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
  remove_old_backups
  echo "$target"
}

remove_old_backups() {
  # Keeps the newest PILOT_BACKUP_KEEP (default 14) backups; only backups/guilddesk-<date>.dump.
  local keep="${PILOT_BACKUP_KEEP:-$(env_value PILOT_BACKUP_KEEP)}" old
  [[ $keep =~ ^[1-9][0-9]*$ ]] || keep=14
  ls -1 "$HERE/backups" 2>/dev/null | grep -E '^guilddesk-[0-9]{8}-[0-9]{6}\.dump$' | sort -r | tail -n +$((keep + 1)) |
    while read -r old; do rm -f -- "$HERE/backups/$old"; echo "Removed an old backup (keeping the newest $keep): $old" >&2; done
}

email_setup() {
  echo "Real emails (invitations, password resets, owner alerts) through your mail service."
  local host port user from password
  read -r -p "SMTP server (e.g. smtp-relay.brevo.com): " host
  [[ $host =~ ^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]] || die "That doesn't look like a server name. Nothing changed."
  read -r -p "Port: 587 (STARTTLS, most services) or 465 (SSL) [587]: " port; port="${port:-587}"
  [[ $port == 587 || $port == 465 ]] || die "Use 587 or 465. Nothing changed."
  read -r -p "Username: " user; [[ -n $user ]] || die "The username is required. Nothing changed."
  read -r -p "Send emails from: " from
  [[ $from =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]] || die "That doesn't look like an email address. Nothing changed."
  password="$(read_secret "SMTP password or API key (not shown): ")"; [[ -n $password ]] || die "The password is required. Nothing changed."
  write_secret smtp-password.txt "$password"; unset password
  set_env PILOT_SMTP_HOST "$host"; set_env PILOT_SMTP_PORT "$port"; set_env PILOT_SMTP_USERNAME "$user"; set_env PILOT_SMTP_FROM "$from"
  if [[ $port == 465 ]]; then set_env PILOT_SMTP_START_TLS false; set_env PILOT_SMTP_USE_SSL true
  else set_env PILOT_SMTP_START_TLS true; set_env PILOT_SMTP_USE_SSL false; fi
  echo "Saved. Restart (./pilot.sh start), then test: ./pilot.sh email test you@example.com"
}

fixed_url_setup() {
  echo "A fixed address through your own Cloudflare tunnel. In Cloudflare Zero Trust: Networks > Tunnels >"
  echo "Create a tunnel (Cloudflared), and a public hostname with service HTTP, URL web:8080."
  local host token
  read -r -p "The public hostname (e.g. support.yourdomain.com): " host
  host="$(printf "%s" "$host" | tr 'A-Z' 'a-z' | sed -e 's#^https://##' -e 's#/*$##')"
  [[ $host =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] || die "That doesn't look like a host name. Nothing changed."
  token="$(read_secret "Tunnel token, the text starting with eyJ (not shown): ")"
  [[ $token =~ ^eyJ[A-Za-z0-9_=-]{40,}$ ]] || die "That doesn't look like a tunnel token. Nothing changed."
  write_secret tunnel-token.txt "$token"; unset token
  set_env PILOT_PUBLIC_URL "https://$host"
  echo "Saved. Run ./pilot.sh start (the address will stay https://$host)"
}

backup_schedule() {
  # Daily at 03:00 through cron (Linux/macOS), for this user.
  local line="0 3 * * * cd '$HERE' && ./pilot.sh backup scheduled >> '$HERE/backups/schedule.log' 2>&1"
  local current; current="$(crontab -l 2>/dev/null | grep -vF "$HERE/pilot.sh backup scheduled" | grep -vF "./pilot.sh backup scheduled" || true)"
  if [[ ${1:-on} == off ]]; then printf "%s\n" "$current" | crontab -; echo "Daily backup turned off."; return; fi
  mkdir -p "$HERE/backups"
  printf "%s\n%s\n" "$current" "$line" | sed '/^$/d' | crontab -
  echo "Daily backup is on: every day at 03:00."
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
  backup)
    if [[ ${2:-} == scheduled ]] && [[ -z "$(compose ps -q postgres 2>/dev/null)" ]]; then
      echo "$(date -Iseconds) skipped: the pilot is not running"; exit 0
    fi
    backup >/dev/null ;;
  backup-schedule) backup_schedule "${2:-on}" ;;
  email)
    case "${2:-}" in
      off) write_secret smtp-password.txt ""
           for n in HOST PORT USERNAME FROM START_TLS USE_SSL; do set_env "PILOT_SMTP_$n"; done
           echo "Back to the local Mailpit inbox after ./pilot.sh start" ;;
      test) [[ -n ${3:-} ]] || die "Usage: ./pilot.sh email test you@example.com"
            compose exec -T api /bin/sh /pilot-bin/app-env.sh python /pilot-bin/send_test_email.py "$3" ;;
      *) email_setup ;;
    esac ;;
  fixed-url)
    if [[ ${2:-} == off ]]; then write_secret tunnel-token.txt ""; set_env PILOT_PUBLIC_URL
      echo "Back to the free Quick Tunnel after ./pilot.sh start"; else fixed_url_setup; fi ;;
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
  *) echo "Usage: $0 start | stop | status | url | check | demo | backup | restore <file> | logs [service]"
     echo "       | backup-schedule [on|off] | email [off | test <address>] | fixed-url [off]"; exit 2 ;;
esac
