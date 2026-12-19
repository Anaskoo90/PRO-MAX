#!/usr/bin/env bash
# Runs the browser end-to-end test against real services.
#
# Needs: PostgreSQL migrated to head, Redis and RabbitMQ reachable through DATABASE_URL, REDIS_URL
# and RABBITMQ_URL (as in CI or local Compose); the Python environment of the platform (uv) with
# the `playwright` package; Node + pnpm for the web app; Chrome (or E2E_BROWSER_CHANNEL="" for
# Playwright's bundled Chromium).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
mail_dir="$(mktemp -d)"
logs="${E2E_LOG_DIR:-$(mktemp -d)}"
py="${E2E_PYTHON:-python}"
test_py="${E2E_TEST_PYTHON:-$py}"
pids=()
cleanup() { for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || true; done; }
trap cleanup EXIT

"$py" "$root/e2e/smtp_sink.py" 2525 "$mail_dir" >"$logs/smtp.log" 2>&1 &
pids+=($!)

(
  cd "$root/services/platform"
  SMTP_HOST=127.0.0.1 SMTP_PORT=2525 SMTP_USE_SSL=false SMTP_START_TLS=false \
  SMTP_FROM_ADDRESS=noreply@guilddesk.test WEB_APP_BASE_URL=http://localhost:5173 \
    exec "$py" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
) >"$logs/api.log" 2>&1 &
pids+=($!)

(cd "$root/apps/web" && exec pnpm exec vite --host localhost --port 5173 --strictPort) >"$logs/web.log" 2>&1 &
pids+=($!)

for url in http://127.0.0.1:8000/health/ready http://localhost:5173/login; do
  for _ in $(seq 1 90); do
    curl -fsS -o /dev/null "$url" && break
    sleep 1
  done
  curl -fsS -o /dev/null "$url" || { echo "not ready: $url"; tail -50 "$logs"/*.log; exit 1; }
done

E2E_MAIL_DIR="$mail_dir" E2E_API=http://127.0.0.1:8000 E2E_WEB=http://localhost:5173 \
  "$test_py" -m pytest -q -p no:cacheprovider "$root/e2e/test_mvp_journey.py" "$root/e2e/test_work_journey.py" "$root/e2e/test_operations_journey.py" "$@" || {
    echo "--- API log tail"; tail -40 "$logs/api.log"; exit 1;
  }
