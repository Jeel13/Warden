#!/bin/sh
# Looks for secret values in a hosted project's container logs, served web assets and recorded evidence.
# Usage (through hosted.sh): secret_scan.sh <project> <env-file>
# Patterns: every secret value of the env file, plus credential-shaped tokens (wda_ agent, wdv_ visitor, wds_
# administrator session, wcs_ customer session, wdc_ one-time code). Prints counts per source only, never a match.
set -eu
PROJECT="$1"; ENV_FILE="$2"
dc() { docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f docker-compose.yml -f docker-compose.hosted.yml "$@"; }
work=$(mktemp -d); chmod 700 "$work"; trap 'rm -rf "$work"' EXIT
for name in POSTGRES_ADMIN_PASSWORD POSTGRES_PASSWORD MERCHANTHUB_DB_PASSWORD MERCHANTHUB_SERVICE_CREDENTIAL ADMIN_PASSWORD \
            MERCHANTHUB_IDENTITY_SIGNING_KEY MERCHANTHUB_DEMO_CUSTOMER_001_PASSWORD MERCHANTHUB_DEMO_CUSTOMER_002_PASSWORD; do
  sed -n "s/^$name=//p" "$ENV_FILE" | tail -1
done | grep -v '^$' > "$work/values"
TOKENS='wd[avsc]_[A-Za-z0-9_-]{20,}|wcs_[A-Za-z0-9_-]{20,}'
found=0
scan() {  # <label> <file>
  values=$(grep -c -F -f "$work/values" "$2" || true)
  tokens=$(grep -c -E "$TOKENS" "$2" || true)
  printf '%-40s %8s bytes   secret values: %s   credential-shaped tokens: %s\n' "$1" "$(wc -c < "$2" | tr -d ' ')" "$values" "$tokens"
  [ "$values" = 0 ] && [ "$tokens" = 0 ] || found=1
}
dc logs --no-color > "$work/logs" 2>&1
scan "container logs (all services)" "$work/logs"
dc exec -T web sh -c 'cat /usr/share/nginx/html/index.html /usr/share/nginx/html/assets/*' > "$work/assets"
scan "served web assets" "$work/assets"
dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA \
  -c "select row_to_json(t) from demo_sessions t" -c "select row_to_json(t) from audit_events t" \
  -c "select row_to_json(t) from api_requests t" -c "select row_to_json(t) from approvals t"' > "$work/evidence"
scan "recorded evidence (sessions, audit, requests, approvals)" "$work/evidence"
dc exec -T web sh -c 'cat /etc/nginx/warden/*.conf' > "$work/nginx"
scan "generated nginx configuration" "$work/nginx"
if [ "$found" = 0 ]; then echo "secret scan: clean"; else echo "secret scan: FOUND secret material (see counts above)"; exit 1; fi
