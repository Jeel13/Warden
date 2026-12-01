#!/bin/sh
# Operations for the hosted judge demonstration (Specification 10). Every command is pinned to ONE Compose project:
#   warden-hosted             (default; the server)         env file deploy/hosted/hosted.env
#   warden-hosted-rehearsal   (WARDEN_HOSTED_REHEARSAL=1)  env file deploy/hosted/rehearsal.env (local rehearsal)
# Never the development project (warden), warden-demo, warden-playground or anything else.
#
#   secrets <domain> [acme-email]   create the env file with fresh secrets (refuses to overwrite)
#   up                       build, provision, migrate, seed, demo operator, administrator, start, health
#   cert-init [--dry-run]    replace the placeholder with a Let's Encrypt certificate (needs DNS; server only);
#                            --dry-run tests the challenge against Let's Encrypt staging and changes nothing
#   cert-renew [--dry-run]   renew if due and reload nginx (run by the systemd timer); --dry-run tests it
#   set-code                 set or rotate the visitor access code (prompted without echo, or from stdin)
#   status | health          containers, readiness, recent sessions (no secrets)
#   force-end                end the live demonstration session and run its cleanup
#   logs [service]           follow logs (rotated: 10 MB x 5 per container)
#   restart [service]        restart the stack or one service (ends a live demonstration session if the backend restarts)
#   close-public             containment: stop nginx, so ports 80, 443 and the owner port stop answering
#   open-public              start nginx again after the problem is fixed
#   backup                   pg_dump of both databases to deploy/hosted/backups/<UTC time>/ (7 kept)
#   restore <backup-dir>     restore both databases (asks for the project name first)
#   update <git-ref>         backup, check out the ref, build, migrate, restart (refuses a dirty work tree)
#   update --current         same, building the current work tree (no git operation)
#   rollback                 check out the previous ref, rebuild, optionally restore the pre-update backup
#   install-timers           systemd timers: certificate renewal (twice daily) and backup (daily)
#   verify [args]            public ingress checks (deploy/hosted/verify_ingress.py)
#   secret-scan              look for secret values in logs, web assets and recorded evidence (prints counts only)
#   teardown                 remove containers and volumes (asks for the project name; backups are kept)
set -eu
cd "$(dirname "$0")/../.."
REPO=$(pwd)
if [ "${WARDEN_HOSTED_REHEARSAL:-}" = "1" ]; then
  PROJECT=warden-hosted-rehearsal; ENV_FILE=deploy/hosted/rehearsal.env
else
  PROJECT=warden-hosted; ENV_FILE=deploy/hosted/hosted.env
fi
BACKUPS=deploy/hosted/backups/$PROJECT
STATE=deploy/hosted/state/$PROJECT
# Compose prefers variables exported in the shell over the env file: unset every configuration variable.
for var in $(sed -n 's/^\([A-Z][A-Z0-9_]*\)=.*/\1/p' .env.example) PUBLIC_DOMAIN ACME_EMAIL HSTS_MAX_AGE PUBLIC_BIND HTTP_PORT HTTPS_PORT OWNER_PORT \
           DEMO_SESSION_SECONDS DEMO_IDLE_SECONDS DEMO_MAX_SESSIONS_PER_HOUR DEMO_MAX_SESSIONS_PER_DAY; do unset "$var"; done
dc() { docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f docker-compose.yml -f docker-compose.hosted.yml "$@"; }
setting() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -1; }   # non-secret settings only
need_env() { [ -f "$ENV_FILE" ] || { echo "missing $ENV_FILE: run '$0 secrets <domain>' first"; exit 1; }; }
confirm() {
  printf '%s\nType the project name (%s) to continue: ' "$1" "$PROJECT"
  read -r answer
  [ "$answer" = "$PROJECT" ] || { echo "aborted"; exit 1; }
}

health() {
  printf 'backend: '
  dc exec -T backend python -c "
import time, urllib.request
for _ in range(60):
    try:
        print(urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3).read().decode()); break
    except Exception:
        time.sleep(1)
else:
    raise SystemExit('not ready')"
  printf 'web: '; dc exec -T web wget -q -O - http://127.0.0.1:8081/nginx-health; echo
  dc ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}\t{{.Ports}}'
}

backup() {
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  dir="$BACKUPS/$stamp"
  umask 077
  mkdir -p "$dir"
  hub_db=$(setting MERCHANTHUB_DB_NAME)
  dc exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$dir/warden.dump"
  dc exec -T db sh -c "pg_dump -U \"\$POSTGRES_USER\" -d '$hub_db' -Fc" > "$dir/merchanthub.dump"
  ls -1d "$BACKUPS"/*/ 2>/dev/null | sort -r | tail -n +8 | while read -r old; do rm -r "$old"; done   # keep the newest 7
  echo "$dir"
}

restore() {
  dir="$1"
  [ -s "$dir/warden.dump" ] && [ -s "$dir/merchanthub.dump" ] || { echo "not a backup directory: $dir"; exit 1; }
  confirm "This REPLACES the Warden and MerchantHub databases of \"$PROJECT\" with $dir."
  hub_db=$(setting MERCHANTHUB_DB_NAME)
  dc stop web backend merchant-hub
  dc exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --single-transaction' < "$dir/warden.dump"
  dc exec -T db sh -c "pg_restore -U \"\$POSTGRES_USER\" -d '$hub_db' --clean --if-exists --single-transaction" < "$dir/merchanthub.dump"
  dc up -d backend merchant-hub web   # the backend's startup recovery ends any session the backup still shows live
  health
}

migrate_and_start() {
  dc run --rm backend alembic upgrade head
  dc run --rm merchant-hub python -m merchant_hub.cli init-schema
  dc up -d --remove-orphans backend merchant-hub web
  health
}

case "${1:-}" in
  secrets)
    [ $# -ge 2 ] || { echo "usage: $0 secrets <domain> [acme-email]"; exit 2; }
    domain=$(printf '%s' "$2" | tr 'A-Z' 'a-z'); email="${3:-}"; owner_port=8443
    [ -z "$email" ] || printf '%s' "$email" | grep -Eq '^[^@ ]+@[^@ ]+\.[^@ ]+$' || { echo "not an email address: $email"; exit 2; }
    printf '%s' "$domain" | grep -Eq '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$' || { echo "not a domain name: $domain"; exit 2; }
    [ -e "$ENV_FILE" ] && { echo "refusing: $ENV_FILE already exists (nothing changed)"; exit 1; }
    extra=""
    if [ "$PROJECT" = warden-hosted-rehearsal ]; then
      owner_port=18444
      extra="--set PUBLIC_BIND=127.0.0.1 --set HTTP_PORT=18080 --set HTTPS_PORT=18443 --set HSTS_MAX_AGE=300"
    fi
    docker build -q -t warden-env-tool ./backend >/dev/null
    # shellcheck disable=SC2086
    docker run --rm --network none -u "$(id -u):$(id -g)" -v "$REPO:/w" -w /w warden-env-tool \
      python /w/demo/generate_env.py /w/.env.example "/w/$ENV_FILE" \
      --set APP_ENV=production --set DOCS_ENABLED=false --set LOG_LEVEL=INFO \
      --set "ADMIN_ALLOWED_ORIGINS=https://$domain,https://127.0.0.1:$owner_port" \
      --set "CONSENT_URL_BASE=https://$domain/consent/" --set "PUBLIC_DOMAIN=$domain" --set "OWNER_PORT=$owner_port" \
      --set "ACME_EMAIL=$email" --set HSTS_MAX_AGE=15552000 $extra
    echo "next: $0 up" ;;
  up)
    need_env
    dc build
    dc up -d db
    dc run --rm backend-tools python -m app.cli provision-databases
    dc run --rm owner-tls-provision
    if [ "$PROJECT" = warden-hosted-rehearsal ]; then rehearsal_ca="--rehearsal-ca"; else rehearsal_ca=""; fi
    # shellcheck disable=SC2086
    dc run --rm cert-placeholder python /hosted/placeholder_cert.py /etc/letsencrypt "$(setting PUBLIC_DOMAIN)" $rehearsal_ca
    dc up -d merchant-hub
    dc run --rm backend alembic upgrade head
    dc run --rm merchant-hub python -m merchant_hub.cli init-schema
    dc run --rm backend python -m app.cli seed
    dc run --rm merchant-hub-provision python -m merchant_hub.cli seed
    dc run --rm admin-provision python -m app.cli provision-admin
    dc run --rm backend python -m app.cli demo-init
    dc up -d --remove-orphans backend merchant-hub web
    health
    echo "next: $0 set-code, then $0 cert-init (server only, after DNS points here)" ;;
  cert-init)
    need_env
    [ "$PROJECT" = warden-hosted ] || { echo "cert-init needs the real domain and public DNS: not available in the rehearsal"; exit 1; }
    domain=$(setting PUBLIC_DOMAIN); email=$(setting ACME_EMAIL)
    email_args="--register-unsafely-without-email"; [ -n "$email" ] && email_args="--email $email --no-eff-email"
    if [ "${2:-}" = "--dry-run" ]; then  # staging, nothing saved: proves DNS, port 80 and the webroot work
      # shellcheck disable=SC2086
      dc run --rm --no-deps certbot certonly --webroot -w /var/www/certbot -d "$domain" --agree-tos --non-interactive \
        $email_args --dry-run
      exit 0
    fi
    # Remove only our placeholder (never a real certificate), then issue through the running nginx (HTTP-01 webroot).
    dc run --rm --no-deps --entrypoint sh certbot -c \
      "if [ -f /etc/letsencrypt/live/$domain/.warden-placeholder ]; then rm -rf /etc/letsencrypt/live/$domain; fi"
    # shellcheck disable=SC2086
    if ! dc run --rm --no-deps certbot certonly --webroot -w /var/www/certbot -d "$domain" --cert-name "$domain" \
        --agree-tos --non-interactive $email_args; then
      dc run --rm cert-placeholder python /hosted/placeholder_cert.py /etc/letsencrypt "$domain"  # nginx can still restart
      echo "certificate issuance failed; the placeholder was restored. Check DNS and port 80, then retry."; exit 1
    fi
    dc exec -T web nginx -s reload
    echo "certificate issued for $domain" ;;
  cert-renew)
    need_env
    if [ "${2:-}" = "--dry-run" ]; then  # renewal end to end against staging; nothing saved, nginx untouched
      dc run --rm --no-deps certbot renew --webroot -w /var/www/certbot --dry-run; exit 0
    fi
    dc run --rm --no-deps certbot renew --webroot -w /var/www/certbot --quiet
    dc exec -T web nginx -s reload ;;
  set-code)
    need_env
    if [ -t 0 ]; then dc run --rm backend python -m app.cli demo-set-code; else dc run --rm -T backend python -m app.cli demo-set-code; fi ;;
  status|health)
    need_env; health; dc run --rm --no-deps backend python -m app.cli demo-status || true ;;
  force-end)
    need_env; dc run --rm backend python -m app.cli demo-force-end ;;
  logs)
    need_env; shift; dc logs -f --tail=200 "$@" ;;
  restart)
    need_env; shift; dc restart "$@"; health ;;
  close-public)
    need_env; dc stop web; echo "public ingress stopped: nothing answers on 80 or 443 (open-public to restore)" ;;
  open-public)
    need_env; dc up -d web; health ;;
  backup)
    need_env; backup ;;
  restore)
    need_env; [ $# -ge 2 ] || { echo "usage: $0 restore <backup-dir>"; exit 2; }; restore "$2" ;;
  update)
    need_env; [ $# -ge 2 ] || { echo "usage: $0 update <git-ref> | --current"; exit 2; }
    mkdir -p "$STATE"
    if [ "$2" != "--current" ]; then
      [ -z "$(git status --porcelain)" ] || { echo "refusing: the work tree has uncommitted changes"; exit 1; }
      git rev-parse HEAD > "$STATE/previous-ref"
    fi
    backup > "$STATE/previous-backup"
    echo "pre-update backup: $(cat "$STATE/previous-backup")"
    if [ "$2" != "--current" ]; then git fetch --tags origin && git checkout --detach "$2"; fi
    dc build
    migrate_and_start ;;
  rollback)
    need_env
    [ -s "$STATE/previous-ref" ] || { echo "no previous ref recorded (rollback follows 'update <git-ref>')"; exit 1; }
    [ -z "$(git status --porcelain)" ] || { echo "refusing: the work tree has uncommitted changes"; exit 1; }
    confirm "Roll back to $(cat "$STATE/previous-ref")."
    git checkout --detach "$(cat "$STATE/previous-ref")"
    dc build
    printf 'Restore the pre-update backup %s too? Needed if the update ran migrations. Type "restore" or press Enter: ' "$(cat "$STATE/previous-backup")"
    read -r answer
    if [ "$answer" = "restore" ]; then restore "$(cat "$STATE/previous-backup")"; fi
    migrate_and_start ;;
  install-timers)
    need_env
    [ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
    user=$(stat -c %U "$REPO")
    for unit in renew backup; do
      if [ $unit = renew ]; then what=cert-renew; when="*-*-* 03,15:17:00"; else what=backup; when="*-*-* 04:41:00"; fi
      cat > "/etc/systemd/system/$PROJECT-$unit.service" <<UNIT
[Unit]
Description=Warden hosted demonstration: $what
[Service]
Type=oneshot
User=$user
WorkingDirectory=$REPO
ExecStart=$REPO/deploy/hosted/hosted.sh $what
UNIT
      cat > "/etc/systemd/system/$PROJECT-$unit.timer" <<UNIT
[Unit]
Description=Warden hosted demonstration: $what
[Timer]
OnCalendar=$when
RandomizedDelaySec=900
Persistent=true
[Install]
WantedBy=timers.target
UNIT
    done
    systemctl daemon-reload
    systemctl enable --now "$PROJECT-renew.timer" "$PROJECT-backup.timer"
    systemctl list-timers "$PROJECT-*" ;;
  verify)
    need_env; shift; python3 deploy/hosted/verify_ingress.py --domain "$(setting PUBLIC_DOMAIN)" "$@" ;;
  secret-scan)
    need_env; sh deploy/hosted/secret_scan.sh "$PROJECT" "$ENV_FILE" ;;
  teardown)
    confirm "This DELETES every container and volume of \"$PROJECT\" (databases, certificates). Backups in $BACKUPS are kept."
    dc --profile tools down -v --remove-orphans
    echo "removed. Delete the Lightsail instance, static IP, snapshots and DNS record as described in RUNBOOK.md." ;;
  *) sed -n '2,27p' "$0"; exit 2 ;;
esac
