# Design — Project foundation

## Compose services (development only)
- `db`: PostgreSQL with a named volume and a `pg_isready` healthcheck. No published ports. Private network only.
- `backend`: FastAPI. Published as `127.0.0.1:8000:8000`. Depends on `db` being healthy. Does not depend on `merchant-hub`.
- `merchant-hub`: separate FastAPI service. No published ports. Internal healthcheck calls its health endpoint from inside the container.
- `frontend`: Vite development server. Published as `127.0.0.1:5173:5173`. The server binds `0.0.0.0` inside the container so the port mapping works. Exposure is limited to loopback by the host binding.
- Required variables use Compose `${VAR:?message}` so a missing value stops startup. No default secrets in Compose or code.
- Migrations and seeding run as explicit one-off commands, for example `docker compose run --rm backend alembic upgrade head` and `docker compose run --rm backend python -m app.cli seed`.
- The README and a comment in the Compose file state that this is a development configuration and not a production deployment.

## Configuration
`app/core/config.py` defines a Pydantic Settings class.
- `APP_ENV`: `development | test | production`.
- Database settings: `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT`. The async URL (`postgresql+psycopg://`) is built in code, with the password kept out of reprs and logs.
- `LOG_LEVEL`, `DOCS_ENABLED` (default false).
- Validation, in all environments: required values present and non-empty; secrets not in a placeholder denylist (including every `.env.example` placeholder, case-insensitive, and common values such as `password`, `changeme`, `secret`).
- Additional validation when `APP_ENV=production`: password length at least 32, `DOCS_ENABLED` false.
- Validation errors name the offending variable but never print its value.
- Admin credentials and the MerchantHub shared secret are not defined here. They are added by the specs that use them.
- `.env.example` lists all variables with placeholders such as `CHANGE_ME_...`. The README shows how to generate a value.
- The test environment uses its own non-placeholder values and database name `warden_test`.

## Backend structure
```
backend/app/main.py            app factory, middleware, exception handlers, routers
backend/app/cli.py             explicit CLI (seed)
backend/app/core/config.py     settings and validation
backend/app/core/database.py   async engine, session factory, bounded connectivity check
backend/app/core/errors.py     reason codes, error envelope, handlers
backend/app/core/logging.py    JSON logging configuration
backend/app/core/middleware.py request ID and request logging
backend/app/core/health.py     /health routes
backend/app/organizations/models.py
backend/migrations/            Alembic, async env.py
backend/tests/unit, backend/tests/integration
```
- **Request ID:** an ASGI middleware generates `uuid4()`, stores it in a context variable and request state, and sets `X-Request-ID` on every response, including error responses. Incoming `X-Request-ID` is ignored.
- **Request logging:** one JSON line per request with `request_id`, `method`, `path` (no query string), `status` and `duration_ms`. The logger never receives bodies or headers.
- **Error envelope:** `{"error": {"code": "<stable_code>", "message": "<short text>", "request_id": "<uuid>"}}`. Handlers cover `HTTPException` (including 404 and 405), request validation errors (code `validation_error`, no echoed input), and unhandled exceptions (code `internal_error`, details logged server-side only by exception type and request ID).
- **Health:**
  - `GET /health/live` returns 200 `{"status": "live"}` with no dependency access.
  - `GET /health/ready` runs `SELECT 1` inside a timeout (2 seconds, via `asyncio.timeout` and a connect timeout). On success it returns 200 `{"status": "ready"}`. On failure or timeout it returns 503 with the envelope and code `dependency_unavailable`. It never checks MerchantHub.
- **Database:** async engine with `postgresql+psycopg`, `async_sessionmaker`, and a session dependency. No `create_all`.
- **Alembic:** async `env.py` reads the URL from Settings. Command-line only. One revision creates `organizations`: `id uuid pk`, `slug text unique not null`, `name text not null`, `created_at timestamptz not null default now()`.
- **Seed CLI:** `INSERT ... ON CONFLICT (slug) DO NOTHING` for slug `merchanthub-demo`, name "MerchantHub Demo". Running it twice leaves one row. It prints only a created or already-present message.
- **Docs and CORS:** OpenAPI docs are enabled only when `DOCS_ENABLED` is true and `APP_ENV` is not production. No CORS middleware is added. The frontend uses the Vite proxy.

## MerchantHub
Separate package at `demo/merchant_hub`, built from the same Python base image and its own pinned requirements file. It exposes `GET /health` only. It has no database access and no business routes. The healthcheck runs inside its container.

## Frontend
React, TypeScript, Vite and Tailwind CSS. A single page with the Warden title, a short "foundation only" notice, navigation items for later features rendered disabled and labeled "Unavailable", and health badges for live and ready. The page polls `/health/live` and `/health/ready` through a typed API client every 10 seconds. Vite proxies `/api` and `/health` to a target set by environment variable (`http://backend:8000` in Compose, `http://127.0.0.1:8000` outside it). `package-lock.json` is committed.

## Dependencies
- Python: exact pins in `backend/requirements.txt` and `demo/merchant_hub/requirements.txt`, with test tooling in `backend/requirements-dev.txt`.
- Node: `package-lock.json`, installed with `npm ci`.

## Tests
- **Unit (no PostgreSQL):** config validation (missing variable, empty value, placeholder, invalid `APP_ENV`, production rules, no value leakage in error text), request ID generation and client-ID rejection, error envelope for 404, 405, validation and unhandled errors, `/health/live` with no database, and logging content (no query string, no body).
- **Integration (real PostgreSQL):**
  - A fixture connects to the Compose `db` service, creates and drops the isolated `warden_test` database, and refuses to run unless `APP_ENV=test` and the database name matches.
  - It covers Alembic upgrade, a schema check on `organizations`, seed run twice yielding one row, `/health/ready` success, and `/health/ready` returning 503 with no internal details when the engine points to an unreachable database.
  - The "stop the DB" manual check is also run against the Compose stack.
- **Scope test:** enumerates the route table and asserts it equals the allowed foundation set (`/health/live`, `/health/ready`, and docs routes only when enabled). It also asserts that `/gateway/x/y` and `/api/v1/anything` return the 404 envelope.
- **Frontend:** `npm run build` and type check. No browser test framework.

## Verification
Build containers, migrate, seed twice, check health, run unit and integration tests, build the frontend, confirm port bindings with `docker compose ps`, stop the database and confirm the readiness failure. Record actual outputs in `docs/kiro-usage.md`. Do not mark unrun checks as passing.

## Deferred
Administrator authentication (agent identity spec), the MerchantHub shared secret (service registry spec), CI/CD, production deployment configuration, Testcontainers.

## Corrections
- Removed the `CORS_ALLOWED_ORIGINS` setting. No CORS middleware exists, so the setting would be unused. The implementation never defined it.
