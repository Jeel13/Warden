#!/bin/sh
# The isolated hosted-demonstration playground project "warden-playground" (Specification 10). Every command is
# pinned to this project: it never touches the development project (warden), warden-demo or any other.
# Requires ./.env (see .env.example). Loopback only; not a public deployment.
#   up        build, provision, migrate, seed, create the demo operator and the administrator, start
#   set-code  set or rotate the visitor access code (prompted without echo, or read from stdin)
#   status    containers, health and recent demonstration sessions (no secrets)
#   force-end end the live demonstration session and run its cleanup
#   logs      follow logs
#   down      stop the project (keeps data)
#   destroy   remove the project's containers and volumes after you type the project name
set -eu
cd "$(dirname "$0")/.."
PROJECT=warden-playground
for var in $(sed -n 's/^\([A-Z][A-Z0-9_]*\)=.*/\1/p' .env.example); do unset "$var"; done
dc() { docker compose -p "$PROJECT" -f docker-compose.yml -f docker-compose.demo.yml -f docker-compose.playground.yml "$@"; }
status() {
  dc ps
  printf 'backend ready: '
  dc exec -T backend python -c "
import time, urllib.request
for _ in range(30):
    try:
        print(urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3).read().decode()); break
    except Exception:
        time.sleep(1)
else:
    print('not ready')" || echo "not ready"
  dc run --rm --no-deps backend python -m app.cli demo-status || true
  echo "playground: https://127.0.0.1:29443/playground (self-signed certificate)"
}
case "${1:-}" in
  up)
    dc up -d --build db
    dc run --rm backend-tools python -m app.cli provision-databases
    dc run --rm tls-provision
    dc up -d --build backend merchant-hub web
    dc run --rm backend alembic upgrade head
    dc run --rm merchant-hub python -m merchant_hub.cli init-schema
    dc run --rm backend python -m app.cli seed
    dc run --rm merchant-hub-provision python -m merchant_hub.cli seed
    dc run --rm admin-provision python -m app.cli provision-admin
    dc run --rm backend python -m app.cli demo-init
    dc restart backend   # the demonstration recovers and starts with the seeded operator
    echo "next: demo/playground.sh set-code"
    status ;;
  set-code) if [ -t 0 ]; then dc run --rm backend python -m app.cli demo-set-code; else dc run --rm -T backend python -m app.cli demo-set-code; fi ;;
  status) status ;;
  force-end) dc run --rm backend python -m app.cli demo-force-end ;;
  logs) dc logs -f --tail=100 ;;
  down) dc down ;;
  destroy)
    printf 'This permanently deletes all data of the "%s" project. Type the project name to continue: ' "$PROJECT"
    read -r answer
    [ "$answer" = "$PROJECT" ] || { echo "aborted"; exit 1; }
    dc down -v --remove-orphans ;;
  *) sed -n '2,13p' "$0"; exit 2 ;;
esac
