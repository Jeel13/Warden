# Kiro usage and validation record

This file records actual Kiro-assisted work. It is written from what was done in the session, not reconstructed.

## Foundation specification (01-project-foundation)

### Process
1. Kiro read the four steering documents and the original foundation spec (requirements, design, tasks) and produced a review: scope summary, architecture, inconsistencies, security risks, gaps and complexity concerns. No code was written.
2. The project owner approved the review and made five decisions: frontend stays in Compose as a dev server; request IDs, error envelope and structured logging are added; fixed demo organization `MerchantHub Demo` / `merchanthub-demo`; `APP_ENV` with secret validation; real PostgreSQL for integration tests via an isolated database. Kiro rewrote the three spec files accordingly and added a criteria-to-task coverage table. Steering documents were not changed.
3. After approval, Kiro implemented tasks 1 to 11 in order, ran tests after each, and ticked a task only after verification.

### Decisions made during implementation
- Python and Node run in Docker only. The host has Python 3.14 and Node 24, which differ from the Python 3.12 steering requirement, so no host toolchain is used.
- Pins were produced by installing the direct dependencies listed in `*.in` files into a clean Python 3.12 environment and freezing.
- `sqlalchemy[asyncio]` is required because SQLAlchemy 2.1 no longer pulls in `greenlet` implicitly. Found by a failing test run.
- No CORS setting exists. The design listed `CORS_ALLOWED_ORIGINS`, but no CORS middleware is added, so the setting would be unused. Requirement 4.4 (no wildcard CORS) holds because no CORS is configured.
- The request ID middleware catches unhandled exceptions itself and returns the 500 envelope. This keeps `X-Request-ID` on 500 responses, which Starlette's outer error middleware would not.
- Uvicorn runs with `--no-access-log` because its access log includes query strings.
- Images copy source and do not bind-mount it. Rebuild after changes.
- MerchantHub is a flat module (`demo/merchant_hub/main.py`). Its tests run through a `WITH_DEV` build argument so the runtime image has no test tooling.
- The Compose `db` and `backend` services were written during task 5 (needed for integration tests) and completed in task 9.
- Docker Desktop was not running at the start. Kiro started it with `open -a Docker`.

### Defects found by verification
- `alembic upgrade head` failed with `No module named 'app'` when run as the console script. The integration tests had invoked `python -m alembic`, which hides the problem. Fixed with `prepend_sys_path = .` in `alembic.ini`, and the integration helper now runs the `alembic` command as documented.
- FastAPI wraps included routers lazily, so a naive route-table scan returned an empty set. The scope test now descends into `original_router`. It relies on that attribute, which may change in later FastAPI versions.
- The scope test initially missed `/docs/oauth2-redirect` when docs are enabled.

### Validation results (actual, 2026-11-28)
| Check | Result |
|---|---|
| Backend tests: unit and integration (`APP_ENV=test`, `POSTGRES_DB=warden_test`) | 64 passed |
| Backend unit tests alone (59 of the above) | passed, no database needed |
| Integration tests with `APP_ENV=development` | refused to run (exit) |
| MerchantHub tests | 2 passed |
| Frontend type check and production build | passed |
| `alembic upgrade head` on the development database | applied, `organizations` and `alembic_version` present |
| Seed run twice | first run created, second run reported already present, one row |
| `/health/live`, `/health/ready` with everything up | 200 and 200 |
| MerchantHub stopped | live 200, ready 200 |
| Database stopped | live 200, ready 503 envelope with no internal details, also through the Vite proxy |
| Database restarted | ready 200 |
| Client `X-Request-ID: evil` on a 404 | server UUID returned, envelope body matches header |
| `POST /health/live` | 405 envelope with `Allow: GET` |
| Compose with `POSTGRES_USER` unset | config error naming the variable |
| Placeholder password, blank `APP_ENV`, invalid `APP_ENV`, short production password | startup refused, message names the variable and no value |
| `docker compose ps` | only backend (127.0.0.1:8000) and frontend (127.0.0.1:5173) publish ports |
| Host connection to 5432 and 9000 | no connection |
| Database password found in container logs | 0 occurrences |

### Not verified
- A hanging (not refusing) database through the full container stack. The bounded timeout is covered by a unit test against an unroutable address (RFC 5737), not by the Compose stack.
- Browser rendering of the frontend. The page was fetched over HTTP and built, but not opened in a browser.
- A fresh-clone run of the README from an empty machine. The steps were exercised piecemeal in this working copy.

### Post-acceptance correction
- The foundation `design.md` no longer lists `CORS_ALLOWED_ORIGINS`, matching the implementation. `requirements.md` criterion 4.4 still mentions wildcard CORS and was left unchanged. It holds trivially because no CORS is configured.

## Service registry and MerchantHub specification (02-service-registry)

### Process
1. Kiro reviewed the steering documents, the foundation spec and the actual repository before writing the specification. The review found that Warden's runtime connected as the container superuser (so "no access to MerchantHub tables" was impossible), that init scripts cannot provision an existing volume, and which foundation tests would need changes. It then produced requirements, design and tasks, with an effort estimate of 6 to 8 hours.
2. The project owner approved the specification with scope reductions: no management routers, MerchantHub without Alembic (explicit `init-schema`, exception documented), static products and inventory, derived tracking, simple revenue, minimal customers, a minimal request-schema subset, and a 3 to 4 hour target. Kiro revised the three spec files and then implemented tasks 1 to 10 in order.

### Decisions and deviations
- Runtime roles are split from the admin role. The existing foundation superuser (`warden`) became `POSTGRES_ADMIN_USER` with its old password. Runtime roles `warden_app` and `merchanthub_app` are created by `provision-databases`, which runs only in the `backend-tools` service (profile `tools`).
- The local `.env` was upgraded by a one-off script that kept every existing line, copied the old credentials into the admin keys, generated new secrets without printing them, wrote mode 600, and left a backup `.env.pre-spec02` (ignored by git). Only key names were printed.
- Test databases are created by provisioning (`--include-test-databases`). The test fixtures reset the schema as the runtime role, so the admin credentials are needed only by the role-isolation tests. The documented Warden test command therefore moved from `backend` to `backend-tools`.
- Foundation tests changed only as the specification allowed: the table-set assertion, the environment fixture (`MERCHANTHUB_BASE_URL`), the route allowlist in the scope test, `truncate ... cascade` in the seed test, and the MerchantHub health-only test (replaced by an approved-route allowlist).
- `MerchantHub` `init-schema` uses SQLAlchemy `create_all(checkfirst=True)` on the same models the application uses. It creates missing tables and never alters existing ones. This is the approved exception to the Alembic requirement.
- Registry management routers are not implemented, so no administrator authentication bypass exists. The API contract is in `design.md`.
- Non-owned and deleted MerchantHub resources return the same 404 as missing ones.
- `MERCHANTHUB_SERVICE_CREDENTIAL` is passed only to the `merchant-hub` service. Warden holds only the secret reference name.
- The Warden seed reports drift and exits 3 without modifying existing records.
- Deviations from the written design: the registry's `get_service_by_slug` is public (used by the seed); the seed accesses `registry._allowed_origin` for its drift comparison (a small private-attribute use, to avoid a second normalization path).

### Defects found by verification
- `JSONB` columns stored Python `None` as JSON `null`, not SQL `NULL`. Found by the seed test (`resource_context is not null` matched endpoints without a context). Fixed with `JSONB(none_as_null=True)`.
- The seed CLI used `session.begin()` after the session had already begun a transaction (`InvalidRequestError`). Found by the seed integration test. Fixed by committing explicitly.
- Two MerchantHub tests asserted the wrong status for a `None` body (415) and an oversize nested body (413). Behavior was correct, and the tests were corrected.
- The first draft of the ambiguity test asserted an exception where the route legitimately resolved. Corrected.

### Validation results (actual, 2026-11-28)
| Check | Result |
|---|---|
| Warden backend tests (219 unit + 27 integration), `backend-tools`, `APP_ENV=test`, `POSTGRES_DB=warden_test` | 246 passed |
| Warden unit tests in the normal `backend` service (no admin credentials) | 219 passed |
| MerchantHub tests (`merchant-hub-test`, `merchanthub_test`) | 91 passed |
| Frontend type check and build | passed |
| Existing development volume: provisioning | roles and databases created, 2 foundation tables moved to `warden_app`, organization row and `created_at` preserved |
| Existing volume: `alembic upgrade head` as `warden_app` | `0001` to `0002` |
| Existing volume: seed run three times | 9 created, then 9 unchanged, then 9 unchanged, 0 drift |
| Fresh volume (scratch project `warden-fresh`, since removed): provision, migrate, seed, init-schema, seed, both test suites | all succeeded, 246 and 91 passed |
| MerchantHub `init-schema` and `seed` twice each | idempotent, "schema ready" and "existing rows left unchanged" |
| MerchantHub credential from inside the Compose network | `/health` 200, `/orders/1042` without credential 401, with a wrong credential 401, context endpoint with the real credential 200 |
| `docker compose ps` | only backend and frontend publish ports (127.0.0.1); db and merchant-hub none; host 5432 and 9000 refuse connections |
| `POSTGRES_ADMIN*` variables in running backend, merchant-hub and frontend | 0 |
| `MERCHANTHUB_SERVICE_CREDENTIAL` in the running backend | not present (present only in merchant-hub) |
| `docker compose up` | starts db, backend, merchant-hub, frontend; no tools services |
| Runtime role isolation from the running containers | `warden_app` to `merchanthub`: denied; `merchanthub_app` to `warden`: denied |
| Startup failures | short or placeholder MerchantHub credential, origin with credentials, placeholder admin password, duplicate role names: refused with the variable named and no value |
| Backend `/health/ready` and Vite proxy after all changes | 200 |

### Not verified
- The shared credential protects only a private Compose network. No attacker model beyond the tests above was exercised.
- Warden-to-MerchantHub calls do not exist yet, so context retrieval and forwarding are untested end to end.
- Performance and long-running behavior of the concurrency tests beyond one run each (20 parallel refunds, 10 same-key requests, one cross-order key race, one concurrent registration race).
- Browser rendering of the frontend.
