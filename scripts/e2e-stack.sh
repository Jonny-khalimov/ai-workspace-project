#!/usr/bin/env bash
# Step 14: start the E2E stack by hand (API in FAKE LLM mode + production web build), for
# debugging tests with `cd web && E2E_REUSE_SERVERS=1 npm run e2e:ui`.
#
#   ./scripts/e2e-stack.sh            # build the web app, then serve API :8000 + web :3000
#   ./scripts/e2e-stack.sh --no-build # reuse the last `next build`
#
# You do NOT need this for a normal run: `cd web && npm run e2e` starts and stops both servers.
# Needs: `supabase start` (local Supabase), uv, Node 22. Ctrl-C stops both servers.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

for port in 3000 8000; do
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Port $port is busy. Stop whatever runs there (a dev server?) and try again." >&2
    exit 1
  fi
done
if ! supabase status >/dev/null 2>&1; then
  echo "Local Supabase is not running: run \`supabase start\` in $ROOT first." >&2
  exit 1
fi

(cd "$ROOT/api" && uv run python tests/fixtures/make_fixtures.py >/dev/null && uv run python -m tests.fixtures.make_lease >/dev/null && uv run python -m tests.fixtures.make_career >/dev/null)
# No Turnstile key = the test stub of the bot check (the same as web/playwright.config.ts).
export NEXT_PUBLIC_TURNSTILE_SITE_KEY=""
# Every test comes from 127.0.0.1: high daily limits for the two public pages.
export LEASE_ANALYSES_PER_DAY_IP=1000 LEASE_ANALYSES_PER_DAY_TOTAL=1000 LEASE_EXPORTS_PER_HOUR_IP=1000 LEASE_QUESTIONS_PER_DAY_IP=1000 LEASE_QUESTIONS_PER_DAY_TOTAL=1000
export CAREER_ANALYSES_PER_DAY_IP=1000 CAREER_ANALYSES_PER_DAY_USER=1000 CAREER_ANALYSES_PER_DAY_TOTAL=1000 CAREER_ATTEMPTS_PER_MINUTE_IP=1000 CAREER_EXPORTS_PER_HOUR_IP=1000 CAREER_QUESTIONS_PER_DAY_IP=1000 CAREER_QUESTIONS_PER_DAY_USER=1000 CAREER_QUESTIONS_PER_DAY_TOTAL=1000
if [[ "${1:-}" != "--no-build" ]]; then
  (cd "$ROOT/web" && npm run build)
fi

pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

(cd "$ROOT/api" && LLM_MODE=fake ENVIRONMENT=local EMAIL_PROVIDER=mailpit SMTP_HOST=127.0.0.1 SMTP_PORT=54325 exec uv run uvicorn app.main:app --host 127.0.0.1 --port 8000) &
pids+=($!)
(cd "$ROOT/web" && exec npm run start) &
pids+=($!)

echo "API (fake LLM mode): http://localhost:8000/health   Web: http://localhost:3000   (Ctrl-C to stop)"
wait
