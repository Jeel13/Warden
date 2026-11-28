# Warden

Warden is an authorization gateway that lets external AI agents call a SaaS provider's existing REST APIs with constrained, revocable permissions. MerchantHub is a fictional demo upstream.

**Status: foundation, service registry, MerchantHub demo upstream, administrator authentication and agent credentials.** The Compose setup here is a **development environment**, not a production deployment configuration.

## Requirements
Docker with Compose v2. Nothing else is needed on the host. No paid services and no LLM.

## Setup
```sh
cp .env.example .env
# Replace every CHANGE_ME value (placeholders are rejected at startup). Generate each secret with:
python3 -c "import secrets; print(secrets.token_urlsafe(32))"

docker compose up -d --build db                                                   # 1. database only
docker compose run --rm backend-tools python -m app.cli provision-databases       # 2. roles + databases (admin credentials)
docker compose up -d --build                                                       # 3. everything else
docker compose run --rm backend alembic upgrade head                               # 4. Warden schema (Alembic)
docker compose run --rm merchant-hub python -m merchant_hub.cli init-schema        # 5. MerchantHub schema
docker compose run --rm backend python -m app.cli seed                             # 6. demo organization + MerchantHub registry
docker compose run --rm merchant-hub python -m merchant_hub.cli seed               # 7. MerchantHub demo data
docker compose run --rm admin-provision python -m app.cli provision-admin          # 8. administrator account (ADMIN_USERNAME / ADMIN_PASSWORD from .env)
```
Every step is idempotent. Migrations and seeds never run automatically. Until step 2 has run, `/health/ready` returns 503 because the Warden runtime role does not exist yet.

### Database roles
| Role | Purpose | Used by |
|---|---|---|
| `POSTGRES_ADMIN_USER` | PostgreSQL superuser | the `db` container and the on-demand `tools` profile only |
| `POSTGRES_USER` (`warden_app`) | owns the `warden` database | backend, Alembic, seed |
| `MERCHANTHUB_DB_USER` (`merchanthub_app`) | owns the `merchanthub` database | MerchantHub |

Neither runtime role is a superuser, and neither can connect to the other's database. The administrator credentials exist only in the `backend-tools` service (profile `tools`), which `docker compose up` never starts. `provision-databases` creates or updates the roles and databases, sets passwords from `.env`, revokes `CONNECT` from `PUBLIC`, and gives the Warden role ownership of existing Warden tables. It never drops data. Add `--include-test-databases` to create `warden_test` and `merchanthub_test` for the test suites.

### Upgrading an existing foundation volume
Changing `POSTGRES_*` variables does not change credentials inside an initialized volume, so the old superuser becomes the admin role and the runtime roles are created by provisioning:
1. In `.env`, set `POSTGRES_ADMIN_USER` and `POSTGRES_ADMIN_PASSWORD` to the old `POSTGRES_USER` and `POSTGRES_PASSWORD` values.
2. Set `POSTGRES_USER=warden_app` and a new generated `POSTGRES_PASSWORD`. Add `MERCHANTHUB_DB_NAME`, `MERCHANTHUB_DB_USER`, `MERCHANTHUB_DB_PASSWORD`, `MERCHANTHUB_BASE_URL` and `MERCHANTHUB_SERVICE_CREDENTIAL` (see `.env.example`). Keep unrelated values.
3. For Specification 03, add `ADMIN_USERNAME`, `ADMIN_PASSWORD` (12 to 128 characters), `ADMIN_ALLOWED_ORIGINS` and the two `AGENT_CREDENTIAL_*` values (defaults exist for all but the first two).
4. Run steps 1 to 8 above. Existing data is preserved.

## Ports
| Service | Reachable from | Address |
|---|---|---|
| frontend (Vite dev server) | host, loopback only | http://127.0.0.1:5173 |
| backend | host, loopback only | http://127.0.0.1:8000 |
| db (PostgreSQL) | private Compose network | no host port |
| merchant-hub | private Compose network | no host port (`http://merchant-hub:9000` inside Compose) |

Check with `docker compose ps`. The frontend proxies `/api` and `/health` to the backend. No CORS is configured.

## Health
- `GET /health/live`: process is up. Touches no dependency.
- `GET /health/ready`: runs a bounded (2 s) `SELECT 1` against PostgreSQL. Returns 503 with the standard error envelope when the database is unavailable. MerchantHub does not affect readiness.
- MerchantHub exposes `/health` inside the Compose network. Compose uses it as the container health check.

## Errors and logs
Every response carries a server-generated `X-Request-ID`. Warden-generated errors use `{"error": {"code", "message", "request_id"}}`. Logs are JSON, one line per request (request ID, method, path without query string, status, duration). Bodies, query strings, credentials and headers are not logged.

## Configuration
See `.env.example` for every variable. `APP_ENV` is `development`, `test` or `production`. Startup fails if a required variable is missing or empty, or if a secret is a known placeholder. In `production` it also fails if the database password is shorter than 32 characters or `DOCS_ENABLED` is true. Error messages name the variable and never print its value. API docs are off unless `DOCS_ENABLED=true`.

## Service registry and MerchantHub
**Registry** (`backend/app/services`): organization-scoped services and endpoints with unique slugs, operation IDs and route signatures, composite organization foreign keys, and an explicit disabled state (no deletes). Upstream destinations must equal the configured `MERCHANTHUB_BASE_URL` origin. `auth_config` holds only a secret reference (`env:MERCHANTHUB_SERVICE_CREDENTIAL`), never a value. Overlapping route templates are rejected (`/orders/{id}` conflicts with `/orders/export`). `resolver.py` is a pure matcher that rejects unknown, disabled, method-mismatched, ambiguous and unsafe paths. The registry has no HTTP routes yet: management routers arrive with administrator authentication in Specification 03.

**MerchantHub** (`demo/merchant_hub`): a fictional upstream with its own database and role. Every route except `GET /health` requires `Authorization: Bearer <MERCHANTHUB_SERVICE_CREDENTIAL>`. Customers, orders and refunds are persisted. Refunds are simulated, take an `Idempotency-Key`, lock the order row, enforce the refundable balance and reject a reused key with different parameters. Delegated callers (identified by `X-Warden-Customer-Id`) see only their own orders and customer record (404 otherwise) and cannot read inventory or revenue. Seeded orders: 1042 and 1043 (`customer_001`), 2045 and 2046 (`customer_002`).

**Privileged credential.** `MERCHANTHUB_SERVICE_CREDENTIAL` is a privileged service credential. Anyone holding it can call MerchantHub as Warden and assert any customer identity. Only authenticated Warden requests may supply trusted identity headers, and the gateway must strip inbound `Authorization` and `X-Warden-*` headers. It is a single shared secret, which is an accepted MVP limitation. Warden does not receive it until the gateway specification.

**Documented exception.** MerchantHub creates its schema with `init-schema` (create-if-missing, never alters tables) instead of Alembic, because it is a demonstration service. Warden uses Alembic.

## Administrator and agent identity
**Administrator.** One account for the demo organization, created by `provision-admin` in the on-demand `admin-provision` service. `ADMIN_USERNAME` and `ADMIN_PASSWORD` (12 to 128 characters, not a placeholder) are read only there: the backend, MerchantHub and frontend never receive them. Running it again with the same password changes nothing. A different password exits 3 without changing the account. `--update-password` replaces the hash and revokes active sessions. Passwords are hashed with Argon2id and never stored, logged or returned.

**Login.** `POST /api/v1/auth/login` sets an HttpOnly, `SameSite=Strict` cookie (`warden_session`; `__Host-warden_session` with `Secure` in production). The token is 256 bits of randomness, only its SHA-256 hash is stored, and sessions last eight hours. `GET /api/v1/auth/me` returns the administrator, organization and CSRF token. `POST /api/v1/auth/logout` revokes the session server-side. Failed logins return one generic response.

**CSRF and origin.** Every state-changing request (and login) must send an `Origin` header exactly matching `ADMIN_ALLOWED_ORIGINS` (default `http://127.0.0.1:5173,http://localhost:5173`; https only in production). Authenticated ones must also send `X-CSRF-Token` (returned by login and `me`, derived from the session, never stored). A missing `Origin` is rejected, so scripts must send one. Browsers send it automatically. No CORS headers are added: the frontend reaches the API through the same-origin Vite proxy.

```sh
# example: sign in and register an agent from a script
curl -s -c jar -H 'Origin: http://127.0.0.1:5173' -H 'Content-Type: application/json' \
  -d '{"username":"<ADMIN_USERNAME>","password":"<ADMIN_PASSWORD>"}' http://127.0.0.1:8000/api/v1/auth/login   # note csrf_token
curl -s -b jar -H 'Origin: http://127.0.0.1:5173' -H 'X-CSRF-Token: <csrf_token>' -H 'Content-Type: application/json' \
  -d '{"name":"Inventory Scout","agent_type":"independent"}' http://127.0.0.1:8000/api/v1/agents
```

**Login rate limiting.** 5 failed attempts per (client address, username) and 20 per address within 15 minutes, then 429 with `Retry-After`. It is in-process and bounded to 10 000 keys, so it resets on restart and applies per process. Behind the Vite proxy every browser shares one client address, so the address limit is shared. Counting the pair keeps a remote attacker from locking the administrator out from another address, but an address that fails repeatedly locks itself out for 15 minutes.

**Agents.** `POST/GET /api/v1/agents`, `GET /api/v1/agents/{id}`, and `POST .../suspend|reactivate|revoke`. New agents are `active`. Suspension is reversible. Revocation is terminal and revokes the agent's credentials. There is no delete.

**Credentials.** `POST /api/v1/agents/{id}/credentials` returns the token (`wda_` + 256 bits) once. Only its SHA-256 hash is stored. Lifetime defaults to 24 hours (`AGENT_CREDENTIAL_DEFAULT_TTL_SECONDS`) and is capped by `AGENT_CREDENTIAL_MAX_TTL_SECONDS` (default 7 days, hard limit 30). `GET .../credentials` lists safe metadata (`status` is `active`, `expired` or `revoked`). `POST .../credentials/{id}/revoke` revokes one. Revocation, expiry and suspension are read from the database on every authentication, with no cache.

**Authenticator.** `app/identity/authenticator.py` provides `authenticate_agent()` and the `agent_principal` dependency, returning an immutable `AgentPrincipal` (organization, agent, credential, agent type). It authenticates identity only: a delegated agent's credential carries no customer authority. Administrator session tokens and agent credentials are distinct tokens in distinct tables arriving through different channels, and neither works as the other. No route uses the dependency yet. The gateway specification will.

**Registry management.** The eight routes under `/api/v1/services` are mounted and require an administrator session. The organization comes only from the session. `resource_context` and `request_schema` can be set when an endpoint is registered but cannot be changed afterwards, because that needs auditing and dependent-policy validation that do not exist yet.

**Audit.** `audit_events` records login success and failure, logout, administrator provisioning, agent and credential lifecycle, and registry changes (including seed creations). Mutations and their events commit together. Failed-login events are written in their own transaction and carry no submitted values. There is no audit query API yet. The log is append-only through the application interface only. It is not tamper-proof: the application's database role can modify the table.

## Tests
Rebuild after code changes (`docker compose build`). Images copy the source and do not bind-mount it.
```sh
# Create the test databases once (needs admin credentials, so it runs in the tools service)
docker compose run --rm backend-tools python -m app.cli provision-databases --include-test-databases

# Warden: unit and integration. Test databases are reset with the runtime role.
# Includes the role-isolation tests, which need admin credentials, so use backend-tools.
docker compose run --rm -e APP_ENV=test -e POSTGRES_DB=warden_test backend-tools pytest

# Warden unit tests only (no PostgreSQL, no admin credentials)
docker compose run --rm backend pytest tests/unit

# MerchantHub (uses merchanthub_test)
docker compose run --rm merchant-hub-test

# Frontend type check and build
docker compose run --rm --no-deps frontend sh -c 'npm run typecheck && npm run build'
```
Integration tests refuse to run unless the database is `warden_test` (`APP_ENV=test`) or `merchanthub_test`.

## Dependencies
Python dependencies are pinned in `backend/requirements.txt`, `backend/requirements-dev.txt` and `demo/merchant_hub/requirements*.txt`. The direct dependencies are listed in the `*.in` files. Node dependencies are locked in `frontend/package-lock.json` (install with `npm ci`).

## Current limitations
- Mounted routes: health, administrator authentication, agent and credential management, registry management. There is no gateway proxy, agent-facing route, consent, policy, delegation, task or approval endpoint yet.
- The frontend has only sign-in, sign-out and the status shell. There are no management pages.
- Agent authentication failures are not audited yet (the gateway specification decides volume and context). Duplicate JSON keys are not rejected on administrator requests.
- `request_schema` is stored and validated as a minimal subset, but not enforced until the gateway exists. `resource_context` and `request_schema` cannot be changed after endpoint registration.
- The gateway must pass the raw, undecoded ASGI `raw_path` to the resolver, which rejects `%` and other unsafe characters. It must validate before any decoding or normalization, and must re-check the upstream origin at dispatch.
- The login limiter is in-process and resets on restart.
- No MerchantHub reset command, no OpenAPI import.
- No CI/CD and no production deployment configuration. Images are development images that include test tooling.
- Not production ready.

See `docs/kiro-usage.md` for how this was built and the recorded validation results.
