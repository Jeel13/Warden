#!/bin/sh
# The isolated demonstration project "warden-demo" (Specification 09). Every command is pinned to this project:
# it never touches the development project (warden) or any other. Requires ./.env (see .env.example).
#   up       build, provision, migrate, seed, create the administrator and the TLS certificate, start
#   status   containers and health
#   logs     follow logs
#   down     stop the project (keeps data)
#   demo     run the guided demonstration (scenarios 1 to 13); add --approve-in-dashboard to approve by hand
#   agent    start the optional LLM Shopping Assistant (needs WARDEN_AGENT_TOKEN and a model; see README)
#   test-web run the production frontend raw-path tests against this project's web server
#   reset    DESTROY this project's database (Warden, MerchantHub, audit history) after you type the project name,
#            then run `up` again. Keeps the TLS certificate and the optional model cache.
set -eu
cd "$(dirname "$0")/.."
PROJECT=warden-demo
# Compose prefers variables already exported in the shell over ./.env. Unset every configuration variable so this
# project always uses its own ./.env (for example after a previous `set -a; . ./.env` for another checkout).
for var in $(sed -n 's/^\([A-Z][A-Z0-9_]*\)=.*/\1/p' .env.example); do unset "$var"; done
dc() { docker compose -p "$PROJECT" -f docker-compose.yml -f docker-compose.demo.yml "$@"; }
confirm() {
  printf 'This permanently deletes all data of the "%s" project (Warden, MerchantHub, audit history).\nType the project name to continue: ' "$PROJECT"
  read -r answer
  [ "$answer" = "$PROJECT" ] || { echo "aborted"; exit 1; }
}
up() {
  dc up -d --build db
  dc run --rm backend-tools python -m app.cli provision-databases
  dc run --rm tls-provision
  dc up -d --build backend merchant-hub web
  dc run --rm backend alembic upgrade head
  dc run --rm merchant-hub python -m merchant_hub.cli init-schema
  dc run --rm backend python -m app.cli seed
  dc run --rm merchant-hub-provision python -m merchant_hub.cli seed
  dc run --rm admin-provision python -m app.cli provision-admin
  status
}
status() {
  dc ps
  printf 'backend ready: '; curl -fsS http://127.0.0.1:28000/health/ready || echo "not ready"
  echo
  echo "dashboard: https://127.0.0.1:28443 (self-signed certificate)   gateway/agents: http://127.0.0.1:28000"
}
case "${1:-}" in
  up) up ;;
  status) status ;;
  logs) dc logs -f --tail=100 ;;
  down) dc down ;;
  demo) shift; set -a; . ./.env; set +a
        dc run --rm --no-deps -v "$PWD/demo/agents:/demo:ro" -e ADMIN_USERNAME -e ADMIN_PASSWORD \
          -e CUSTOMER_USERNAME=customer_001 -e CUSTOMER_PASSWORD="$MERCHANTHUB_DEMO_CUSTOMER_001_PASSWORD" \
          backend python /demo/guided_demo.py "$@" ;;
  agent) shift
        T=""; case " $* " in *" --prompt "*) T="-T" ;; esac   # scripted prompts: no terminal needed
        dc run --rm --no-deps $T -v "$PWD/demo/agents:/demo:ro" -w /demo -e WARDEN_AGENT_TOKEN \
          -e LLM_BASE_URL="${LLM_BASE_URL:-http://ollama:11434/v1}" -e LLM_MODEL="${LLM_MODEL:-qwen2.5:3b}" -e LLM_API_KEY \
          backend python -m llm_agent "$@" ;;
  test-web) dc build -q backend-tools && dc run --rm -e APP_ENV=test -e POSTGRES_DB=warden_test -e WEB_URL=https://web --no-deps backend-tools \
              pytest -q -p no:cacheprovider tests/integration/test_frontend_origin.py ;;
  reset) confirm; dc --profile llm down --remove-orphans
         docker volume rm -f "${PROJECT}_warden-db" >/dev/null   # demo data only; the TLS certificate and model cache are kept
         up ;;
  *) sed -n '2,13p' "$0"; exit 2 ;;
esac
