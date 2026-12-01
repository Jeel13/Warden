#!/bin/sh
# Bring up and provision the isolated browser-verification stack (project warden-browser). Idempotent.
# Usage: demo/browser/stack.sh up | down    ("down" removes the isolated project and its volume only)
set -eu
cd "$(dirname "$0")/../.."
dc() { docker compose -p warden-browser -f docker-compose.yml -f docker-compose.browser.yml "$@"; }
case "${1:-up}" in
  up)
    dc up -d --build db
    dc run --rm backend-tools python -m app.cli provision-databases
    dc up -d --build
    dc run --rm backend alembic upgrade head
    dc run --rm merchant-hub python -m merchant_hub.cli init-schema
    dc run --rm backend python -m app.cli seed
    dc run --rm merchant-hub-provision python -m merchant_hub.cli seed
    dc run --rm admin-provision python -m app.cli provision-admin
    echo "isolated stack: frontend http://127.0.0.1:15173  backend http://127.0.0.1:18000"
    ;;
  down)
    dc down -v --remove-orphans
    ;;
  *) echo "usage: $0 up|down" >&2; exit 2 ;;
esac
