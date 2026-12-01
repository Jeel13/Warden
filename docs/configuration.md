# Configuration, installation and operations

## Projects
| Project | Purpose | Ports (loopback only) | Start |
|---|---|---|---|
| `warden` (default) | development: Vite dev server, backend in `development` mode | frontend `5173`, backend `8000` | steps below |
| `warden-demo` | evaluation and demonstration: production frontend (nginx, TLS), backend in `production` mode | dashboard `28443` (https), backend and gateway `28000` | `demo/stack.sh up` |
| `warden-browser` | isolated browser checks on the dev server | `15173`, `18000` | `demo/browser/stack.sh up` |

Each project has its own volumes. PostgreSQL and MerchantHub never publish ports. Only the on-demand `tools` services receive the PostgreSQL administrator credentials, and only `merchant-hub-provision` and the test services receive the demo customer passwords.

## Environment variables (`.env`)
Run `demo/setup-env.sh` to create `.env` with fresh random secrets and an Ed25519 key pair. It needs only Docker and never overwrites an existing file. Alternatively, copy `.env.example` to `.env` and replace every `CHANGE_ME` value by hand. Placeholders are rejected at startup.

Generate a secret with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. The Ed25519 key-pair command is in `.env.example`.

| Variable | Used by | Purpose and rules |
|---|---|---|
| `APP_ENV` | Warden | `development`, `test` or `production`. Production requires HTTPS admin origins and a database password of at least 32 characters, disables API docs and uses `Secure` `__Host-` cookies. `warden-demo` sets `production`. |
| `LOG_LEVEL` | Warden, MerchantHub | default `INFO` |
| `DOCS_ENABLED` | Warden | OpenAPI docs; must be `false` in production |
| `POSTGRES_ADMIN_USER`, `POSTGRES_ADMIN_PASSWORD` | `db`, `backend-tools` only | PostgreSQL superuser, used for provisioning |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | Warden | runtime role `warden_app` (not a superuser) and database `warden` |
| `POSTGRES_HOST`, `POSTGRES_PORT` | all | `db`, `5432` |
| `MERCHANTHUB_DB_NAME`, `MERCHANTHUB_DB_USER`, `MERCHANTHUB_DB_PASSWORD` | MerchantHub | runtime role `merchanthub_app`, database `merchanthub` |
| `MERCHANTHUB_BASE_URL` | Warden | the only upstream origin Warden forwards to (`http://merchant-hub:9000`) |
| `MERCHANTHUB_SERVICE_CREDENTIAL` | Warden, MerchantHub | privileged shared credential (at least 32 characters); never given to agents |
| `ADMIN_ALLOWED_ORIGINS` | Warden | browser origins allowed for admin and customer mutations (no wildcards) |
| `AGENT_CREDENTIAL_DEFAULT_TTL_SECONDS`, `AGENT_CREDENTIAL_MAX_TTL_SECONDS` | Warden | default 86400 and 604800 (hard bound 30 days) |
| `ADMIN_USERNAME`, `ADMIN_PASSWORD` | `admin-provision` only | the administrator account (password 12 to 128 characters) |
| `MERCHANTHUB_IDENTITY_SIGNING_KEY` | MerchantHub | Ed25519 private key (base64 PEM) that signs customer assertions |
| `MERCHANTHUB_IDENTITY_VERIFY_KEY` | Warden | the matching public key |
| `IDENTITY_ISSUER`, `IDENTITY_AUDIENCE` | both | default `merchanthub-demo` and `warden` |
| `MERCHANTHUB_DEMO_CUSTOMER_001_PASSWORD`, `MERCHANTHUB_DEMO_CUSTOMER_002_PASSWORD` | `merchant-hub-provision`, tests | fictional customer passwords; stored as scrypt hashes by the seed |
| `CONSENT_URL_BASE` | Warden | where the consent page is served; `warden-demo` overrides it |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | LLM agent only | optional; defaults are local Ollama and `qwen2.5:3b` |

Not in `.env`:
- `WARDEN_AGENT_TOKEN`, which is passed at launch for one LLM-agent session;
- `FRONTEND_URL` and `WEB_URL`, which are set for the frontend-origin tests.

Built-in Warden defaults (see `backend/app/core/config.py`):

| Setting | Default |
|---|---|
| consent TTL | 900 s |
| maximum delegation lifetime | 86400 s |
| task lifetime (default / maximum) | 900 s / 3600 s |

## Development setup (`warden` project)
```sh
docker compose up -d --build db                                                     # 1. database
docker compose run --rm backend-tools python -m app.cli provision-databases         # 2. roles and databases
docker compose up -d --build                                                         # 3. services
docker compose run --rm backend alembic upgrade head                                 # 4. Warden schema
docker compose run --rm merchant-hub python -m merchant_hub.cli init-schema          # 5. MerchantHub schema
docker compose run --rm backend python -m app.cli seed                               # 6. registry, demo agents and policies
docker compose run --rm merchant-hub-provision python -m merchant_hub.cli seed       # 7. demo customers and orders
docker compose run --rm admin-provision python -m app.cli provision-admin            # 8. administrator
```
Every step is idempotent and nothing runs automatically. The frontend is at <http://127.0.0.1:5173> and the backend at <http://127.0.0.1:8000>.

## Evaluation and demo setup (`warden-demo` project)
`demo/stack.sh up` performs the same steps for `warden-demo`, adds the self-signed TLS certificate (`tls-provision`, into a named volume), and starts the nginx frontend.

| Command | Effect |
|---|---|
| `demo/stack.sh status` | containers and health |
| `demo/stack.sh logs` | follow logs |
| `demo/stack.sh down` | stop; data is kept |
| `demo/stack.sh reset` | type `warden-demo` to confirm; deletes the demo database volume and runs `up` |
| `demo/stack.sh demo` | guided demonstration |
| `demo/stack.sh agent` | LLM agent |
| `demo/stack.sh test-web` | production frontend tests |

The script never touches another project.

## Health
```sh
curl -fsS http://127.0.0.1:28000/health/ready         # demo backend (database reachable)
curl -fsSk https://127.0.0.1:28443/health/live        # through the production frontend
curl -fsS http://127.0.0.1:8000/health/ready          # development backend
```
- `/health/live` touches no dependency.
- `/health/ready` runs a bounded `SELECT 1` and returns 503 with the error envelope when the database is unavailable.

## Shutdown
- `docker compose down` stops the development project and keeps its volume.
- `demo/stack.sh down` stops the demo project.
- Volumes are deleted only with `demo/stack.sh reset` (demo) or an explicit `docker compose down -v` that you run yourself.

## Troubleshooting
| Symptom | Cause and fix |
|---|---|
| `/health/ready` returns 503 right after setup | provisioning (step 2) has not run, or the database is still starting |
| startup error naming a variable | a missing or placeholder value in `.env`; values are never printed |
| `ADMIN_ALLOWED_ORIGINS must use https in production` | expected outside `warden-demo`: use `APP_ENV=development` for the dev project |
| sign-in on the demo dashboard fails with 403 | the browser origin is not `https://127.0.0.1:28443` (for example `localhost`); use the exact URL |
| browser certificate warning on 28443 | the certificate is self-signed for loopback evaluation; accept it, or replace `cert.pem`/`key.pem` in the `warden-demo_frontend-tls` volume |
| guided demo stops with "order 1042 has only … cents refundable" | the demo data was used already: `demo/stack.sh reset` |
| `/gateway/...` on the frontend returns 404 JSON | by design: the gateway is served on the backend origin only (port 28000 or 8000) |
| LLM agent reports "model endpoint unreachable" | start the `ollama` service and pull the model (see the README), or set `LLM_BASE_URL` |
| sign-in fails or services cannot reach the database after you used another checkout | Compose prefers variables exported in your shell over `./.env`. `demo/stack.sh` unsets them itself; for plain `docker compose` commands, open a new shell or `unset` them |
| integration tests refuse to start | they require `APP_ENV=test` and `POSTGRES_DB=warden_test`; run `provision-databases --include-test-databases` once |
