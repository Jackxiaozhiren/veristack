#!/usr/bin/env bash
# Veristack governance stack helper. Works from any directory.
#
#   /Users/jackson/veristack/deploy/docker/stack.sh up      # build + start + wait healthy
#   .../stack.sh smoke                                      # trigger the demo through the console
#   .../stack.sh logs
#   .../stack.sh down            (keep the data volume)
#   .../stack.sh down -v         (also delete the data volume)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
COMPOSE=(docker compose -f "$ROOT/deploy/docker/docker-compose.yml")
CONSOLE_URL="http://127.0.0.1:8788"
GATEWAY_URL="http://127.0.0.1:8787"

require_docker() {
  if ! docker info >/dev/null 2>&1; then
    echo "Docker daemon is not running." >&2
    echo "Start Docker Desktop first, wait until 'docker info' succeeds, then rerun." >&2
    exit 1
  fi
}

cmd_up() {
  require_docker
  "${COMPOSE[@]}" up -d
  echo "waiting for the console to become healthy ..."
  for _ in $(seq 1 60); do
    if curl -fsS "$CONSOLE_URL/healthz" >/dev/null 2>&1; then
      echo "console: $CONSOLE_URL"
      echo "gateway: $GATEWAY_URL"
      echo "postgres: localhost:55432 (warehouse / analytics)"
      echo "next: $0 smoke   (or click 'Run demo scenario' in the console)"
      exit 0
    fi
    sleep 2
  done
  echo "stack did not become healthy; inspect with: $0 logs" >&2
  exit 1
}

cmd_rebuild() {
  require_docker
  "${COMPOSE[@]}" up -d --build
}

cmd_smoke() {
  require_docker
  curl -fsS "$GATEWAY_URL/healthz" >/dev/null
  curl -fsS -X POST "$CONSOLE_URL/api/demo/run" | python3 -c '
import json, sys
d = json.load(sys.stdin)
for step in d["steps"]:
    print("%2d. %-45s %-17s %s" % (
        step["step"], step["label"], step["status"], step["detail"]["reason_code"]))
print("blocked=", d["blocked"], "pending=", d["pending"], "ledger=", d["ledger"]["detail"])
'
}

cmd_state() {
  curl -fsS "$CONSOLE_URL/api/state?limit=5" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print(json.dumps(d["stats"], indent=2))
'
}

case "${1:-up}" in
  up) cmd_up ;;
  rebuild) cmd_rebuild ;;
  smoke) cmd_smoke ;;
  state) cmd_state ;;
  logs) require_docker; "${COMPOSE[@]}" logs --tail=80 "${@:2}" ;;
  down) require_docker; "${COMPOSE[@]}" down "${@:2}" ;;
  *)
    echo "usage: $0 {up|rebuild|smoke|state|logs|down [-v]}" >&2
    exit 2
    ;;
esac
