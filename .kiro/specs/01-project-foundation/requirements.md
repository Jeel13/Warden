# Requirements — Project foundation

## Goal
Establish a runnable, tested development skeleton without implementing authorization features prematurely. The Compose setup is a development environment, not a production deployment configuration.

## Acceptance criteria

### R1. Local startup
1.1 When a developer follows the README setup, Docker Compose shall start PostgreSQL, Warden backend, MerchantHub and the frontend (Vite development server) with no paid or LLM dependency.
1.2 Compose shall fail to start a service that lacks a required variable instead of substituting a default secret.

### R2. Health
2.1 Warden shall expose `/health/live`, which returns success without contacting any external dependency.
2.2 Warden shall expose `/health/ready`, which performs a bounded PostgreSQL connectivity check and returns 503 with the standard error envelope when the check fails or times out.
2.3 MerchantHub availability shall not affect Warden's `/health/live` or `/health/ready`.
2.4 MerchantHub shall expose a health endpoint, used by an internal Compose health check.
2.5 Health responses shall not expose configuration values, connection strings, versions or exception details.

### R3. Database, migrations and seed
3.1 Alembic shall be configured for the async SQLAlchemy engine and psycopg 3 driver, and shall be run by an explicit command. The backend shall not run migrations on startup.
3.2 The initial migration shall create only the `organizations` table: UUID `id`, unique `slug`, `name`, and `created_at` as `timestamptz`.
3.3 An explicit seed CLI command shall create the organization named "MerchantHub Demo" with slug `merchanthub-demo`. The command shall be idempotent, keyed on the unique slug, and shall not be reachable through any HTTP route.

### R4. Configuration and secrets
4.1 Configuration shall load from environment variables, including `APP_ENV` with the values `development`, `test` and `production`. Any other value shall fail startup.
4.2 Startup shall fail when a required variable is missing or empty, in every environment. No fallback secret shall exist in code or Compose files.
4.3 Startup shall fail when a secret equals a known placeholder value, such as the values in `.env.example`, in every environment.
4.4 When `APP_ENV=production`, startup shall also fail if the database password is shorter than 32 characters, API documentation is enabled, or CORS allows a wildcard origin. No permissive CORS shall be configured in any environment.
4.5 `.env.example` shall list every required variable with non-secret placeholders, and `.env` shall be git-ignored.
4.6 Administrator credentials and upstream shared secrets are not required in this specification.

### R5. Network exposure
5.1 PostgreSQL and MerchantHub shall not publish host ports and shall be reachable only on the private Compose network.
5.2 The backend and frontend shall publish host ports bound to `127.0.0.1` only.

### R6. Request IDs, errors and logging
6.1 The backend shall generate a server-side UUID request ID for every request, ignore any client-supplied request ID, and return it in the `X-Request-ID` response header.
6.2 Every Warden-generated error response (including 404, 405, validation errors and unhandled exceptions) shall use one envelope containing a stable reason code, a short message and the request ID, and shall not expose internal exception details or echo request input.
6.3 The backend shall emit structured (JSON) request logs containing request ID, method, path without query string, status code and duration.
6.4 Logs shall not include request or response bodies, query strings, credentials or sensitive headers by default.

### R7. Frontend
7.1 The frontend shall display a Warden shell with the Warden title, minimal navigation placeholders clearly marked unavailable, and the live and ready health states from the backend.
7.2 The frontend shall not imply that any authorization feature is implemented.
7.3 In development, the frontend shall reach the backend through the Vite proxy for `/api` and `/health`.

### R8. Tests
8.1 Unit tests shall cover configuration validation (R4), request ID and error envelope behavior (R6) and liveness, and shall not require PostgreSQL.
8.2 Integration tests shall use the Compose PostgreSQL service with an isolated test database, and shall refuse to run unless `APP_ENV=test` and the database name is the designated test database.
8.3 Integration tests shall cover migration application, seed idempotency, readiness success, and readiness failure when the database is unreachable.
8.4 A test shall verify that the backend registers only the foundation routes, and that `/gateway/...` and `/api/v1/...` requests return the 404 error envelope.
8.5 Verification shall record actual results. Tests that were not run shall not be reported as passing.

### R9. Dependencies
9.1 Python dependencies shall be pinned to exact versions in a committed requirements file.
9.2 The Node dependency lockfile shall be committed.

### R10. Documentation
10.1 The README shall describe setup, migration and seed commands, test commands, ports, and current limitations, and shall state that the Compose configuration is for development only.
10.2 `docs/kiro-usage.md` shall document actual Kiro-assisted work, specification decisions and validation results, and shall not contain fabricated usage.
10.3 The documentation shall state that administrator authentication is deferred to the agent identity specification, and that CI/CD and production deployment configuration are deferred.

### R11. Scope limits
11.1 No public proxy, admin mutation, administrator authentication, consent, token or management endpoint shall be implemented in this specification.
11.2 MerchantHub shall expose a health endpoint only. No business routes shall exist.
