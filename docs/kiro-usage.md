# Kiro usage and validation record

This file records actual Kiro-assisted work. It is written from what was done in the session, not reconstructed.

## Overview: how Kiro was used
- **Steering:** four always-included steering documents (`.kiro/steering/product.md`, `security.md`, `structure.md`, `tech.md`) set the product scope, the mandatory security invariants, the architecture boundaries and the conventions. Every specification was checked against them.
- **Specifications:** nine sequential specs in `.kiro/specs/NN-*/`, each with `requirements.md` (numbered acceptance criteria), `design.md` (pre-implementation findings, data model, decisions, a revised estimate) and `tasks.md` (ordered tasks with a coverage map from criteria to tasks):

  | Spec | Topic |
  |---|---|
  | 01 | foundation |
  | 02 | registry and MerchantHub |
  | 03 | identity |
  | 04 | policy engine |
  | 05 | gateway |
  | 06 | delegation and tasks |
  | 07 | approvals |
  | 08 | dashboard and audit |
  | 09 | demo, deployment and submission |

  Each specification was reviewed and accepted by the project owner before the next one started.
- **Sequential implementation:** one task at a time, with its tests run, marked `[x]` only after verification. Scope changes and deviations were recorded in the spec and here rather than made silently.
- **Pre-implementation verification:** from Specification 05 onwards, each spec began by verifying the previous one. That found the idempotency-scope defect (07), the default-upstream test exposure (07 follow-up) and the scope-compatibility defect (09).
- **Testing practices actually used:**
  - unit and real-PostgreSQL integration tests;
  - Hypothesis property tests for the evaluator (`tests/unit/test_evaluator_properties.py`, 8 properties);
  - one deliberate mutation check of the evaluator (recorded below: detected, 14 failures);
  - concurrency tests with real row locks;
  - failure injection: transport faults and database triggers;
  - raw-socket path tests;
  - real-browser verification with Google Chrome through `playwright-core`;
  - fresh-installation runs in separate Compose projects.
- **Defects found by verification**, all fixed, each with a regression test or recorded evidence:
  - an idempotency scope that let a retry under a new task execute again (07);
  - integration tests able to reach the development MerchantHub (07; the accidental refund was restored with authorization);
  - the Vite proxy forwarding normalized `/api/../gateway` paths to the gateway (08);
  - a pre-upgrade reservation compatibility gap (09);
  - `%00` forwarded by the dev proxy (09).
- **Implementation corrections:** where a test or browser run failed because of the test itself (fixture wiring, script races, client-side URL normalization), the test was fixed and the cause recorded; assertions were not weakened.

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

## Identity and credential management specification (03-agent-identity)

### Process
1. Kiro reviewed the steering documents, the three completed specifications and the repository, then wrote requirements, design and tasks for Specification 03 and implemented tasks 1 to 10 in order, running tests after each. The project owner had pre-approved routine decisions.

### Decisions
- **Session token and CSRF:** session tokens are `wds_` plus 256 random bits, stored only as SHA-256. The CSRF token is derived (`SHA-256("warden-csrf:" + session token)`) rather than stored, so a database read reveals neither. It is returned by login and `me` and kept in memory by the frontend.
- **Origin policy:** state-changing requests and login require exactly one `Origin` header equal to an allowlisted origin. A missing `Origin` is rejected. No CORS headers exist, so the Vite proxy stays the integration path.
- **Rate limiter:** in-process, keyed by (address, username) and address, bounded to 10 000 keys. Trade-offs are documented in the README.
- **Administrator provisioning:** a separate `admin-provision` service (profile `tools`) holds `ADMIN_USERNAME` and `ADMIN_PASSWORD`. It does not hold PostgreSQL administrator credentials. The password is not given to the backend.
- **Audit:** `audit_events.organization_id` is nullable only for `auth.login_failed` (enforced by a check constraint), so a failed login for an unknown username has no organization. The failed-login event is written in its own transaction. Every other mutation and its event share one transaction (explicit `transaction()` context per request, not dependency teardown).
- **Registry routes:** the management schema accepts only `enabled` and `risk_level` for endpoint updates, so `resource_context` and `request_schema` cannot change after registration. `RegistryService` itself is unchanged.
- **Agent revocation** also revokes all of the agent's credentials in the same transaction.
- **Credential TTL:** default 24 hours, maximum 7 days, hard bound 30 days. Production requires https origins, which changed two foundation unit tests (they now set `ADMIN_ALLOWED_ORIGINS`).
- **Seed** records `registry.*` creation events with actor `system`.
- **Local `.env`** was extended by appending keys only. A generated administrator password was written to `.env` (mode 600) and was never printed.
- **Dependency:** `argon2-cffi` (pins: argon2-cffi 25.1.0, argon2-cffi-bindings 26.2.0, cffi 2.1.1, pycparser 3.12).

### Defects found by verification
- A service method named `list` shadowed the builtin inside the class body and broke the annotation `list[Credential]` at import time. Renamed to `list_agents`.
- The limiter reported `Retry-After` one second too high. Fixed with `math.ceil`.
- Two foundation unit tests built a production configuration with the default http origins and failed after the new https rule. Test environments were updated.
- A test helper used an async generator where a list was needed, and two CSRF tests kept the client's default `Origin`. Corrected.
- The frontend container ran a stale bundle until the image was rebuilt. Detected from an unchanged bundle hash.
- The end-to-end check created an "Inventory Scout" agent in the development database. Its agent and credential rows were deleted with SQL so the name stays free. Its audit events remain.

### Validation results (actual, 2026-11-28)
| Check | Result |
|---|---|
| Warden backend (258 unit + 127 integration), `backend-tools` | 385 passed |
| Warden unit tests in the normal `backend` service | 258 passed |
| MerchantHub | 91 passed |
| Frontend type check and build | passed |
| Migrations 0003 and 0004 on the development database | head is `0004` |
| Migration downgrade 0004 to 0002 to 0001, then upgrade | passed (integration test) |
| `provision-admin` twice | `created`, then `unchanged` |
| Seed after migration | 9 unchanged, 0 drift |
| `ADMIN_USERNAME` or `ADMIN_PASSWORD` present in running backend, merchant-hub, frontend | 0 |
| Through the Vite dev server (port 5173): `me` before login | 401 |
| Bad login | 401 `invalid_credentials` |
| Login | 200, cookie flags `HttpOnly`, `SameSite`, `Path`, `Max-Age` |
| Create agent without Origin, without CSRF token | 403 `csrf_failed` each |
| Create agent, issue credential, list credentials, revoke | 201, 201 (`wda_`, 47 characters, `Cache-Control: no-store`), listing has 7 safe keys and no token, 200 |
| Logout, then `me` | 204, then 401 |
| Ports after rebuild | backend and frontend on 127.0.0.1 only |

### Not verified
- Browser behavior of the login form (cookie handling, form states). Only type check, build and an HTTP sequence through the proxy were run.
- Production cookie behavior (`__Host-` name, `Secure`) end to end. It is covered by a unit test of the attributes, not by a production deployment.
- Concurrent lifecycle transitions beyond the row lock design (no race test was written).
- Login timing equalization is by design (one Argon2 verification per attempt), not measured.
- Behavior with several Uvicorn workers (the limiter is per process).

## Deterministic policy engine specification (04-policy-engine)

### Process
1. Kiro reviewed the steering documents, Specifications 01 to 03 and the repository, wrote requirements, design and tasks, and implemented tasks 1 to 10 in order, running tests after each. The owner pre-approved routine decisions. The host `sed` is BSD, so edits used Python.

### Decisions
- **Pure core:** definition parsing is hand-written (no Pydantic) so the evaluator and its parser import only the standard library. A test inspects imports and forbidden calls.
- **Operation-grouped policies:** a policy's rules apply to every targeted operation, so each rule's fields must be valid for all of them. The demonstration policies are split by operation group. No per-rule operation filter was added, to keep the rule shape the owner specified.
- **Evaluation errors deny the whole request.** Skipping a rule that cannot be evaluated could skip a deny. Authors guard conditions by ordering them.
- **Delegation and task are hard boundaries**, not rules, and have no defaults, so a caller cannot omit them and appear unrestricted. Delegated agents always require verified delegation. Independent agents never do.
- **`value_from` is limited to trusted fields**, so agent-controlled values cannot be used as the authoritative side of a comparison.
- **Audit `details` column:** policy definitions are nested and larger than the flat 200 character metadata allows, so audit events gained a nullable, validated `details` JSONB (size, depth and forbidden-key checks at every depth). Full definitions at each version replace a revision table.
- **`created_by` is nullable** (null for the system seed), with an organization-scoped composite foreign key.
- **Optimistic concurrency:** `expected_version` plus `SELECT ... FOR UPDATE`. No-op updates return the policy unchanged with no version bump or audit event. Enabling an enabled policy returns 409.
- **Error envelope** gained an optional `detail` string for safe structural locations. It is additive and absent from other errors.
- **Seed** creates the two agents (through `AgentService`, actor `system`) and five policies, and reports agent or policy drift with exit 3. Disabled state is not drift. Seeded agents remain in development data. Tests use unique tenants and never delete development records.

### Defects found by verification
- The pure-module test first used substring searches and flagged the word "logging" in a docstring, then flagged `re.compile`. It now inspects the syntax tree.
- A test helper that builds conditions always included a literal value, so several `value_from` cases were invalid for the wrong reason. Corrected with a dedicated helper.
- A Specification 03 test asserted that no `policies` table exists. It now excludes `policies` from that list.
- A deeply nested literal in a test had unbalanced braces. Replaced by a loop.
- No defect was found in the evaluator or services themselves by the tests. Mutation checks (below) were run to confirm the property tests can fail.

### Validation results (actual, 2026-11-28)
| Check | Result |
|---|---|
| Warden backend (548 unit + 206 integration), `backend-tools` | 754 passed |
| Warden unit tests in the normal `backend` service | 548 passed |
| MerchantHub | 91 passed |
| Property tests (Hypothesis, 200 examples each, 8 properties) | passed |
| Mutation checks of the evaluator: boundaries ignored; review counted as allow; policy sorting removed; allow overriding deny | each caught by the matching property test |
| Mutation: evaluation errors ignored | not caught by the property tests (covered by unit tests on the reason code, not re-run against the mutation) |
| Migration 0005 on development database | head is `0005` |
| Downgrade 0005 to 0004 to 0002 to 0001, then upgrade | passed (integration test) |
| Seed run twice on the development database | 7 created, then 7 unchanged, 0 drift, exit 0 |
| Development data after seeding | 2 agents, 5 enabled policies at version 1 with null creator, 0 credentials |
| Through the Vite proxy: list without a session | 401 |
| After login: list | 5 policies |
| Stale-version PATCH | 409 `version_conflict` |
| No-op PATCH | 200, version still 1 |
| `POST /api/v1/policies/evaluate` | 405 |

### Not verified
- Behavior under several Uvicorn workers, and the policy loader at scale (no performance test).
- Concurrent mutation tests used 6 parallel PATCH requests on one policy, one run. No randomized race testing.
- The gateway integration (context construction from real requests and upstream context) does not exist yet. The context models and boundaries were designed from the steering invariants, and will need adjusting if the gateway needs different inputs.
- No browser or UI check, because there is no policy UI.

## Pre-specification check: evaluator mutation "ignore evaluation errors"
Requested after Specification 04. The mutation replaced `except _EvaluationError: return _deny("evaluation_error")` with `pass` in a throwaway container copy of `evaluator.py` (the repository file was never edited; its MD5 `4509bbf8d2a5cad4dc302dc87167aa06` was identical before and after). Running `tests/unit/test_evaluator.py` and `tests/unit/test_evaluator_properties.py` against the mutant gave **14 failed, 72 passed**: 13 evaluator unit tests (missing owner or resource, type mismatches, strict integer comparisons, `in` and `not_in`, absent fields, short-circuit guards, one unevaluable rule denying, stored policies with unsupported fields) and one property (`test_decisions_do_not_depend_on_policy_or_rule_order`). A rebuilt image with the original file then passed all 86. The mutation is detected.

## API gateway specification (05-api-gateway)

### Process
1. Kiro ran the mutation check above, reviewed the steering documents, Specifications 01 to 04 and the repository, wrote requirements, design and tasks, and implemented tasks 1 to 9 in order, running tests after each. Edits used Python (BSD `sed` on the host).

### Decisions
- **Evaluator order changed** (`delegation` before `customer_entitlement`). The same checks run. Only the reported reason for a double failure changed, so a delegated agent without delegation reports `delegation_required`. Customer entitlement is now required only when delegation is required, and still enforced whenever supplied. Four regression tests cover this. All Specification 04 tests still pass.
- **`resolve_route`** was added next to `resolve_for_service` to return the service snapshot (origin, timeout, organization) and the endpoint's organization. The pure resolver is unchanged.
- **Boundaries from state.** `organization` compares the principal's organization with the service's, the endpoint's and every loaded policy's. `agent_scope` re-reads the agent's status at decision time. Neither is a constant.
- **Early denial** only for resource-independent reasons (`no_applicable_policy`, `boundary_*`, `delegation_*`, `task_*`, `invalid_context`), so Inventory Scout's order requests and every delegated request cause no upstream call at all. Other early outcomes are discarded and the request proceeds to context retrieval, because a resource-less evaluation can differ from the final one.
- **Existence is not an oracle.** A context 404 is recorded as `resource_unavailable` but returned as `no_matching_allow`, with the same explanation.
- **No query parameters.** The registry has no query schema, so any query string is rejected (422 `invalid_query`).
- **Upstream errors pass through.** 4xx and 5xx JSON responses are returned with their status (for example MerchantHub's 409 `refund_exceeds_balance`). 3xx, non-JSON and oversize responses become 502 `upstream_invalid_response` with `execution_status: confirmed_response`, because a response proves the call was processed.
- **Failure classes** follow what is known about sending: connect errors and connect or pool timeouts are `failed_pre_dispatch`, everything after sending began is `unknown`.
- **Idempotency key** for mutating methods: `wk-` plus a SHA-256 of organization, agent and the agent's key, or `wr-` plus the request ID. Both satisfy MerchantHub's key format.
- **Authentication failures** go only to the `warden.security` logger (request ID and reason label), never to `api_requests` or `audit_events`, because no trusted organization is known.
- **Error envelope** gained `extra` trusted fields (`reason_code`, `explanation`, `execution_status`).
- **Compose:** `MERCHANTHUB_SERVICE_CREDENTIAL` is now in the shared Warden runtime anchor (backend, backend-tools, admin-provision) as well as `merchant-hub`. `backend-tools` waits for `merchant-hub` to be healthy so real-upstream tests can run.

### Defects found by verification
- `method_not_allowed` had no HTTP status mapping, so 405 responses turned into 500 (`KeyError`). Fixed.
- httpx `MockTransport` responses are pre-read, so streaming them failed and every allowed request looked like an unknown outcome (504). The test double now wraps bodies as streams, as a real transport delivers them. The client itself was correct (verified separately against a socket server).
- Test logic errors (an extra call in the existence-oracle test, a convoluted query test, the client's own `Connection: keep-alive` header counted as forwarded) were corrected. Spoofed `Connection` values are still proven absent.
- An agent-credential check against the admin API reused the gateway client after a cookie was set on it. It now uses a fresh client.

### Validation results (actual, 2026-11-29)
| Check | Result |
|---|---|
| Warden backend (714 unit + 334 integration), `backend-tools`, final run after all changes | 1048 passed |
| Warden unit tests in the normal `backend` service | 714 passed |
| MerchantHub | 91 passed |
| Gateway integration with instrumented upstream (`test_gateway.py`) | 63 passed |
| Failure handling, persistence failures, network classes, origin, ASGI raw paths (`test_gateway_failures.py`) | 42 passed |
| Raw request lines over a real Uvicorn socket (`test_gateway_socket.py`) | 10 passed. Uvicorn passed every unsafe line through unchanged and Warden returned 400 `invalid_path` itself |
| Real Warden to MerchantHub (`test_gateway_merchanthub.py`, reads and denials only) | 4 passed |
| Upstream client against a local socket server (`test_gateway_upstream.py`) | 17 passed, including a real 5-second-sleep timeout reported as unknown and a never-contacted redirect target |
| Migration 0006 on the development database | head is `0006` |
| `seed` after migration | 9 and 7 unchanged, 0 drift |
| `demo/agents/gateway_smoke.py` against the running Compose stack | 10/10 checks passed (see table below), credentials revoked |
| `api_requests` rows written by the demo | 8, with decisions and states matching the table |
| `wda_` strings in backend logs, service credential in any container log | 0 and 0 |
| `MERCHANTHUB_SERVICE_CREDENTIAL` present in running backend, merchant-hub, frontend | 1, 1, 0 |
| MerchantHub orders after all runs | unchanged (refunded_cents 0, 0 refunds), statuses as seeded |
| Ports | backend and frontend on 127.0.0.1 only |

Demonstration output (actual):
```
PASS  Inventory Scout    GET /products                      200 ok, 4 items
PASS  Inventory Scout    GET /inventory                     200 ok, 4 items
PASS  Inventory Scout    GET /orders/1042                   403 access_denied (no_applicable_policy)
PASS  Inventory Scout    DELETE /orders/1042                403 access_denied (no_applicable_policy)
PASS  Inventory Scout    GET /reports/revenue               403 access_denied (no_applicable_policy)
PASS  Shopping Assistant GET /products                      403 access_denied (delegation_required)
PASS  Shopping Assistant GET /orders/1042                   403 access_denied (delegation_required)
PASS  Shopping Assistant POST /orders/1042/refund           403 access_denied (delegation_required)
PASS  Inventory Scout    GET /products after revocation     401 invalid_credential
PASS  Shopping Assistant GET /products after revocation     401 invalid_credential
10/10 checks passed; credentials revoked
```

### Not verified
- Mutations against the real MerchantHub through the gateway (refund, delete) were not executed, to keep development data unchanged. They are covered with the instrumented upstream only.
- Behavior under several Uvicorn workers and sustained load.
- Crash recovery: a process killed between `dispatching` and the outcome leaves the row `dispatching`. This is the intended durable state, but no crash was simulated and nothing reconciles it.
- The Vite dev server does not proxy `/gateway`. Browser access to the gateway is not a goal, and agents use the backend port.

## Customer delegation and task-scoped authorization (06-delegation-and-tasks)

### Process
1. Kiro reviewed the steering documents, Specifications 01 to 05 and the repository, wrote requirements, design and tasks (with a revised estimate of 7 to 9 hours against the 4 to 6 hour target, recorded in `design.md`), and implemented tasks 1 to 11 in order with tests after each. No security requirement was reduced to meet the estimate.

### Decisions
- **Assertions:** Ed25519 (`EdDSA`) JWTs via PyJWT 2.15.1 and cryptography 50.0.2 (pinned in both services). The key pair was generated into `.env` (base64 PEM) without printing. Warden receives only the public key, MerchantHub only the private key.
- **Customer sign-in path:** Warden forwards the customer's password once to MerchantHub's private assertion route (narrow `/api/v1/customer/login`). It is never stored or logged. This keeps MerchantHub private at the cost of the password transiting Warden in memory.
- **Code delivery:** the authorization code is minted when the initiating bootstrap credential reads an approved request, rather than at approval, so its plaintext never has to be stored or shown in the browser. Each read replaces the previous code. Only hashes are stored.
- **Consent binding:** the customer session is bound to one consent session, the assertion carries that consent ID, and approval must quote the displayed `scope_hash` (which also covers agent, service and lifetime).
- **Ceiling:** an operation can be requested only if an enabled policy targeting the agent has an allow rule for it. Deny-only operations (`orders.delete`) are rejected as `scope_exceeded`.
- **Trusted execution controls** live in a new `endpoint_controls` table created by the seed (the seed never modifies existing registry rows). They mark `orders.refund` as task-required with budget field `amount_cents` and MerchantHub's no-effect statuses.
- **Ownership** for delegated requests is enforced by the gateway after trusted context retrieval (`resource_not_owned`, shown as `no_matching_allow`), in addition to the policies and MerchantHub's own checks.
- **Entitlements** come from a new MerchantHub route on every delegated request. A suspended customer or one without `refunds_enabled` is denied by Warden and again by MerchantHub at execution.
- **Reservations** lock the delegation row, then the task row. The same order is used for task creation and settlement. Release returns both counters and the operation count. 2xx consumes, no-effect statuses and pre-dispatch failures release, everything else retains.
- **Idempotency keys** are required only for budget-consuming requests by delegated or task credentials. A bootstrap credential is denied `delegation_required` before that check. This was changed after the Specification 05 smoke script showed a 422 instead of the expected 403.
- **Audit:** `customer` was added as an audit actor type (migration extends the check constraint). Customer events carry the external-user ID, never a login name or password.
- **Isolated real-upstream tests:** `backend-tools` mounts `demo/merchant_hub` read-only and starts a real MerchantHub with Uvicorn on a random port against the new `merchanthub_e2e` database (provisioned with `--include-test-databases`). Warden talks to it over real HTTP. The development MerchantHub data was never mutated.
- **Migration `0007`** downgrade deletes delegated and task credentials and the gateway records made with them (development-only, destructive), because they cannot exist without their parents.

### Defects found by verification
- `NoReferencedTableError` on credential issuance: the new foreign keys referenced tables whose models were not imported by the application. Fixed by importing the delegation and gateway models in `main.py`.
- The first full run after `0007` failed the downgrade test because `api_requests` rows referenced delegated credentials. The downgrade now deletes those rows first.
- A test fixture inserted an ambiguous SQL parameter type, a duplicate external subject, and a NOT VALID check constraint (which MerchantHub correctly treated as a duplicate refund, not a 500). Corrected: the ambiguous-error test now uses a trigger that raises, so MerchantHub answers 500.
- PyJWT reports a future `iat` as `ImmatureSignatureError`. It is now mapped to the `lifetime` reason.
- Scope-guard entries for future routes that now exist were updated.

### Validation results (actual, 2026-11-29)
| Check | Result |
|---|---|
| Warden backend (790 unit + 424 integration), `backend-tools`, final run | 1214 passed |
| Warden unit tests in the normal `backend` service | 790 passed |
| MerchantHub (including new identity, entitlement and schema-upgrade tests) | 109 passed |
| Consent, login, assertion replay and substitution, code exchange (`test_consent.py`, real MerchantHub) | 35 passed |
| Task grants (`test_task_grants.py`) | 19 passed |
| Delegated gateway with real MerchantHub and a fault-injecting transport (`test_delegated_gateway.py`) | 23 passed, including 6 concurrent requests on one remaining operation (exactly 1 refund), 6 concurrent duplicates (1 refund), a timeout after real execution (reservation retained, refund present), a MerchantHub 409 (released), audit failure (no reservation, no call) |
| Scripted demonstration over real HTTP (`test_delegation_e2e.py` running `demo/agents/delegated_demo.py`) | 31/31 checks passed. Exactly two refunds (2500 and 2000 on order 1042) on `merchanthub_e2e`. Two consumed reservations |
| Credential purpose migration on the development database | 1 delegated-agent credential became `bootstrap`, 1 independent stayed `independent` |
| Development seed | 1 execution control created, everything else unchanged |
| Specification 05 smoke script against the development stack | 10/10 |
| Browser flow through the Vite dev server | consent page and `/customer` serve the app (200). Wrong password 401, real sign-in 200, consent view showed agent and operations, rejection 200, agent saw `rejected` with no code |
| Development MerchantHub data afterwards | orders unchanged, 0 refunds. Warden: 0 delegations, 1 rejected consent session |
| Signing key in backend, verify key in merchant-hub, customer passwords in backend | absent (0) |
| Customer password, signing key, `wda_`/`wdc_`/`wcs_` tokens in container logs | 0 |

Scripted demonstration output (actual):
```
PASS  bootstrap credential: GET /products                     403 access_denied (delegation_required)
PASS  request delegation                                      201 ok
PASS  customer sign-in (verified by MerchantHub)              200 ok
PASS  customer views the exact consent                        200 ok
PASS  customer approves                                       200 ok
PASS  agent picks up the one-time code                        200 ok
PASS  agent exchanges the code                                201 ok
PASS  code replay                                             400 invalid_grant
PASS  delegated: GET /orders/1042 (own order)                 200 ok
PASS  delegated: GET /orders/2045 (another customer's)        403 access_denied (no_matching_allow)
PASS  delegated: GET /inventory                               403 access_denied (delegation_scope)
PASS  delegated: GET /reports/revenue                         403 access_denied (delegation_scope)
PASS  delegated: refund without a task                        403 access_denied (task_required)
PASS  create task (order 1042, 10000, one refund)             201 ok
PASS  task: refund 2500                                       201 ok
PASS  task: second refund (operation used)                    403 access_denied (task_operations_exhausted)
PASS  task: GET /orders/1043 (outside the task)               403 access_denied (task_scope)
PASS  create a fresh task                                     201 ok
PASS  fresh task: refund 7500 (review required)               403 approval_required (review_required)
PASS  fresh task: refund 12000 (over the task limit)          403 access_denied (amount_limit_exceeded)
PASS  create a task with a 3000 budget                        201 ok
PASS  small task: refund 2000                                 201 ok
PASS  small task: refund 2000 (over the task budget)          403 access_denied (budget_exceeded)
PASS  create a task above the delegation's remaining budget   422 scope_exceeded
PASS  complete the fresh task                                 200 ok
PASS  completed task: GET /orders/1042                        401 invalid_credential
PASS  customer management sign-in                             200 ok
PASS  customer revokes the delegation                         200 ok
PASS  delegated after revocation: GET /orders/1042            401 invalid_credential
PASS  task after delegation revocation: GET /orders/1042      401 invalid_credential
PASS  Inventory Scout (independent): GET /products            200 ok
31/31 checks passed; issued credentials revoked
```

### Not verified
- The consent pages in a real browser (only type check, build and an HTTP sequence through the Vite server).
- A process crash between reservation and outcome (the `reserved` state is covered by the outcome-persistence failure test, not a real crash).
- Multiple Warden workers. Row locks serialize across connections, but only one process was tested.
- The delegation-budget denial at reservation time is covered by `test_new_tasks_never_replenish_the_delegation_budget` (with an enlarged order total in the isolated database), not by the scripted demo, whose order balances are the seeded ones.

## Human approvals and controlled execution (07-human-approvals)

### Process
1. Before writing the specification, Kiro verified Specification 06 with new regression tests (`test_spec06_verification.py`, 8 tests) covering:
   - concurrent code polling;
   - binding of code delivery to the initiating credential;
   - cross-task idempotency;
   - reservation revalidation;
   - single settlement;
   - unaffected independent agents.
2. Kiro wrote requirements, design and tasks (revised estimate 5 to 6 hours, recorded in `design.md`) and implemented tasks 1 to 9 in order, with tests after each.

### Specification 06 verification findings
- **Defect: idempotency scope included the task.** A retry of the same logical refund (same agent, delegation, operation and client key) under a new task was executed again. The scope is now organization, agent, delegation, operation and client key (`app/gateway/delegated.py::idempotency_scope`).
- **Hardening: settlement locking.** Settlement now locks the delegation, then the task, then re-reads the reservation `FOR UPDATE` with `populate_existing`, and settles at most once. A test settles the same reservation concurrently and checks the counters move once.
- Polling, delivery binding, reservation revalidation and independent agents behaved as specified. No change was needed there.

### Decisions
- **Approval execution creates a separate `api_requests` row** (`execution_request_id`). The original REVIEW row is never rewritten. Reservations reference the execution request.
- **Pipeline:** `_run` was split into `_authorize` (parse, resolve, controls, validation, evaluation, eligibility), then either `_create_approval` (REVIEW) or `_enforce` plus `_dispatch` (ALLOW). Approval execution calls the same `_authorize` with the stored request. There is no second engine.
- **Policy snapshot:** a new pure helper `applicable_policy_versions` in `app/policies/evaluator.py` lists the applicable policy IDs and versions. The evaluator's decision logic is unchanged.
- **Binding hash** over:
  - organization, agent, credential, delegation and task;
  - service, endpoint, operation and method;
  - the stored request, the idempotency scope, the policy snapshot and the review requirements.

  Execution recomputes it, and a mismatch invalidates the approval with `integrity`.
- **Invalidation rules:**
  - a changed policy snapshot gives `policy_changed`;
  - a current DENY uses its own reason code;
  - review requirements that are not a subset of the approved ones give `review_changed`.
- **Lock order:** approval, then delegation, then task for the claim. Direct reservations keep delegation, then task.
- **Outcome mapping:**
  - consumed or 2xx gives `executed`;
  - released gives `failed`;
  - a non-2xx response to a non-mutating method gives `failed`;
  - anything else gives `unknown`.

  An outcome that cannot be recorded leaves the approval `executing`. `executing` and `unknown` are never reclaimed.
- **Agent status view** omits the deciding administrator and the note. For delegated approvals it requires the same delegation, so bootstrap credentials get 404.
- **Test isolation:** the shared integration `app` fixture now uses an upstream transport that refuses every request. Tests that need an upstream must override it (see the defects below).

### Defects found by verification
- **A test run mutated the development MerchantHub.** An early version of `test_approvals.py` used the administrator client from the shared `app` fixture, whose upstream was the real Compose `merchant-hub:9000`. The approve call therefore sent a real refund of 7500 on order 1042 to the development dataset. It was detected because the instrumented double recorded no business calls. Fixes:
  - the approvals tests now share one app with the double;
  - the shared fixture refuses all upstream traffic.

  The stray refund was reverted afterwards with the user's authorization (see "Corrective action" below).
- Audit events written in one transaction share `now()`. A test that ordered them by `created_at, id` was nondeterministic, so ties are now broken by event type.
- Table scope guards in `test_agent_authenticator.py` and `test_demo_policies.py` asserted that no `approvals` table exists. They now assert that no approval rows are created there.
- The demo's policy edit failed on a null description in the test tenant. It is now null-safe.

### Validation results (actual, 2026-11-29)
| Check | Result |
|---|---|
| Warden backend (792 unit + 480 integration), `backend-tools`, final run | 1272 passed |
| Warden unit tests in the normal `backend` service | 792 passed |
| MerchantHub | 109 passed |
| Specification 06 verification (`test_spec06_verification.py`) | 8 passed |
| Approvals with the instrumented upstream (`test_approvals.py`) | 29 passed. Covers creation without dispatch; idempotent and concurrent creation; execution exactly once; concurrent approve/approve and approve/reject; rejection; expiry; replacement parameters refused; tampering; CSRF and organization isolation; listing; policy change; new DENY; authority and context changes; no-effect failure; unknown never reclaimed; unrecorded outcome; claim failure; agent status access |
| Delegated approvals with the real MerchantHub on `merchanthub_e2e` (`test_delegated_approvals.py`) | 19 passed. Covers one consumed reservation per execution; two pending approvals for one task operation; 3 concurrent approvals (1 executed, 2 invalidated, 1 refund); direct and approval execution sharing the budget; 6 authority-ending changes; entitlement and ownership changes; status access (404 for bootstrap and other agents); unknown outcome (retained); MerchantHub 409 (released, `failed`) |
| Scripted demonstration (`test_delegation_e2e.py`) | 68/68 checks. Refunds on `merchanthub_e2e`: 2500, 7500 and 2000 on order 1042, and 1000 on order 1043. 4 consumed reservations. Approvals: 1 executed, 1 rejected, 1 expired, 5 invalidated (3 `credential_revoked`, 1 `policy_changed`, 1 `budget_exceeded`) |
| Development migration | `alembic current` = `0008 (head)` |
| Development seed | everything unchanged |
| Specification 05 smoke script | 10/10 |
| Frontend | type check and build pass. Through the Vite server: page 200, `/api/v1/approvals` anonymous 401, signed in 200 |

Notes on the demonstration:
- "refund 12000 (over the task limit)" is still 403, but its reason is now `budget_exceeded`, not `amount_limit_exceeded`. The delegation budget is checked first, and it already has 10000 used after the approved 7500.
- Revoking or completing a task, and revoking a delegation, revoke the stored credential. The approval is therefore invalidated as `credential_revoked`, the first check that fails.

### Not verified
- The Approvals page in a real browser. Only the type check, the build and HTTP requests through the Vite server were run.
- A process crash during `executing`. That state is covered by the outcome-persistence failure test, not a real crash.
- Multiple Warden processes approving concurrently. Row locks serialize across connections, but only one process was tested.
- Approval expiry capped by credential expiry. The task-capped case is tested, and the credential cap uses the same `min()`.

### Corrective action: accidental refund on the development MerchantHub (authorized by the user)
**Target.** The development `merchant-hub` service is configured with `MERCHANTHUB_DB_NAME=merchanthub` on host `db`. The restore ran in that database (`current_database() = merchanthub`). The isolated databases `merchanthub_e2e` and `merchanthub_test`, and Warden's databases, were not touched.

**Identification.**
- **The refund:** the development MerchantHub held exactly one refund, `59f6b1f2-67f1-4544-955a-a1623c1855e6`: order 1042, 7500 USD, no reason, created 2026-11-29 17:21:53.990 UTC.
- **The matching request:** its request log (which starts at container start, 16:49:28) has exactly one successful `POST /orders/1042/refund 201`, at 17:21:53.995. The other seven refund attempts, all on 1042, returned 409 and changed nothing.
- **The source:** the development Warden recorded no `api_requests` in that window, so the call came from the test process. The baseline before Specification 07 was 0 refunds.
- **Before the restore:** order 1042 was `delivered`, total 12000, refunded 7500, so 4500 refundable.

**Restore.**
- **Backup:** the refund and order rows were saved to `/tmp/warden-merchanthub-1042-backup-20261129113719.json`, outside the repository.
- **Transaction:** one guarded transaction ran in the development database. It aborted unless the database was `merchanthub` and exactly one refund existed. It deleted that refund by ID, order, amount and creation time, and set order 1042's `refunded_cents` from 7500 to 0. That update was conditioned on total 12000, refunded 7500 and status `delivered`. Each statement had to affect exactly one row.
- **Left alone:** nothing else was changed. No reset, no other rows, and Warden's request records and audit events are intact (40 `api_requests`, 106 `audit_events` in the development Warden).

**Result.** Order 1042: `delivered`, total 12000, refunded 0, refundable 12000. The refunds table is empty. Orders 1043, 2045 and 2046 and the 2 customers are unchanged.

**Isolation audit and fixes.** Before this change, integration tests could still reach the development MerchantHub in two ways:
- **`test_gateway_merchanthub.py` (Specification 05) by design:** it read products, inventory and orders, and sent `DELETE /orders/1042` through Warden, relying on Warden to deny the deletes. Its earlier runs appear in the development MerchantHub log.
- **Default-upstream apps:** applications built without a transport override (`test_agent_authenticator.py`, `test_database.py`) pointed at the development origin, though they made no upstream calls.

Changes:
- `test_gateway_merchanthub.py` now targets the isolated real MerchantHub (`merchanthub_e2e`, same code and seed, still over real HTTP).
- A session-wide autouse fixture, `development_upstream_blocked` in `tests/integration/conftest.py`, makes httpx's real transports refuse the configured development origin (its host name and resolved addresses) before sending. This covers the shared fixture, default-upstream applications, the recording transport's inner client and ad hoc clients. The in-process isolated servers on 127.0.0.1 stay reachable.
- The shared `app` fixture also keeps its refusing transport.
- `test_upstream_isolation.py` proves each path. The shared fixture and a default-upstream app both yield `failed_pre_dispatch`, an ad hoc async or sync client gets `ConnectError`, and the isolated hub stays reachable.

**Validation (actual).**
| Check | Result |
|---|---|
| Warden backend (792 unit + 484 integration), full run | 1276 passed |
| `test_upstream_isolation.py` and the retargeted `test_gateway_merchanthub.py` | 4 + 4 passed |
| Development MerchantHub request log (excluding Compose health checks) before and after the full run | 71 and 71: the test suite sent it nothing |
| Development MerchantHub data after the full run | all orders `refunded_cents` 0, 0 refunds |


## Audit, dashboard and product experience (08-audit-and-dashboard)

### Process
1. **Survey.** Kiro read the steering documents, Specifications 01 to 07 and the repository: pipeline, recorder, audit, admin routers and the frontend.
2. **Proxy experiment.** Before writing the specification, Kiro checked how Vite's proxy handles gateway paths, using a temporary `/gateway` proxy rule and a read-only Inventory Scout credential. The experiment was reverted and the credential revoked. The development MerchantHub data was unchanged (0 refunds).
3. **Specification.** Kiro wrote requirements, design and tasks (revised estimate 7 to 9 hours, against the 4 to 5 hour target) and implemented tasks 1 to 13 in order, with tests after each.

### Decisions
- **Trace.** A bounded `api_requests.trace` (at most 12 fixed stage keys, a fixed status vocabulary) is recorded by the existing recorder at existing pipeline checkpoints. A failure marks the stage mapped from the reason code, or the stage in progress, and clears later recorded stages, except `not_applicable`. The display derives `not_reached` and `unknown`. No pass is ever inferred. The evaluator's decision logic is unchanged.
- **Origin column.** `api_requests.origin` is backfilled from `approvals.execution_request_id`, so dashboards never count approval executions as agent submissions.
- **Indexes.** Only two were added: `audit_events (organization_id, request_id)` and `(organization_id, target_id)`, for the inspector and audit links. The request and audit lists use the existing `(organization_id, created_at)` indexes.
- **Reads.** The request list and audit list each load in one statement with outer joins (agent, credential purpose, service, both approval roles; actor names). Audit data is redacted again on read.
- **Budget breakdown.** Computed from `budget_reservations`. `unknown` amounts are retained and never shown as available.
- **Frontend libraries.** A small History API router and SVG charts. The only new runtime dependency is `lucide-react` 1.84.0. There is no router or UI-kit dependency.
- **Gateway origin.** The gateway stays on the backend origin. The Vite middleware refuses ambiguous paths and answers `/gateway` itself.
- **Browser stack.** Browser verification runs against a separate Compose project (`warden-browser`) with its own volume and ports. `playwright-core` 1.65.1 drives the host's Google Chrome. Nothing is downloaded and the development data is not used.

### Defects found by verification
- **Proxy normalization (pre-existing since Specification 01, security).** Vite's `/api` and `/health` proxy rules forwarded `/api/../gateway/...` and `/api/%2e%2e/gateway/...` to Warden after resolving the dot segments. Warden then saw a normal `/gateway/...` path, and its gateway answered (`invalid_credential` with a dummy token). The new middleware refuses such paths with 400 before the proxy. A 29-case raw-socket test checks that no such response carries Warden's `X-Request-ID`.
- **Customer pages readable.** The customer pages inherited the new dark body text color. They now set their own light colors and `color-scheme`.
- **Sidebar count.** The pending-approval count in the sidebar did not update after a decision on the same page. A decision now triggers a refresh, and the browser check covers it.
- **Script defects.** The browser script had defects of its own: arguments in the wrong order, Node `fetch` normalizing `%2e%2e` client-side, and a heading wait that matched the edit page. They were fixed in the script, not the application.

### Validation results (actual, 2026-11-29)
| Check | Result |
|---|---|
| Warden backend (815 unit + 557 integration including the 29 frontend-origin cases), `backend-tools` | 1372 passed |
| Warden unit tests in the normal `backend` service | 815 passed |
| MerchantHub | 109 passed |
| Trace recording (`test_trace_recording.py`, plus 3 delegated stage tests on the real hub) | 9 + 3 passed |
| Dashboard aggregation (`test_dashboard_api.py`) | 5 passed. Covers 2 ALLOW, 1 DENY, 1 rejected and 1 REVIEW counted once, 1 approval execution counted separately, unknown and unrecorded outcomes, empty buckets, cross-organization isolation and 422s |
| Explorer, inspector and audit (`test_explorer_api.py`) | 24 passed. Covers filters, pagination, approval linkage, unknown outcome shown as `possibly`, historical rows without a trace, 15 invalid-filter cases, redaction of legacy secret-looking keys, cross-organization isolation and authentication |
| Budget breakdown and execution controls (real hub) | 3 passed (consumed 2500, unknown 1500, available 16000 of 20000) |
| Frontend type check and production build | pass (338.7 kB JS, 98.1 kB gzip) |
| Browser verification (real Chrome, isolated stack) | 32/32 |
| Development migration | `0009 (head)`. 74 existing requests: 66 historical (trace null), 8 traced (smoke run) |
| Development seed and Specification 05 smoke | unchanged, 10/10 |
| Development MerchantHub after everything | all orders `refunded_cents` 0, 0 refunds |

The browser run covered:
- sign-in, wrong password, deep link, sidebar navigation, refresh and health indicators;
- empty states;
- agent registration, and credential issuance shown once, absent from the DOM, storage and URL afterwards, and revoked through confirmation;
- customer consent in the browser;
- a 7500 approval executed with a double click (one execution, sidebar count updated);
- a 6000 approval rejected;
- the inspector for the execution record (stages, consumed reservation, dispatch "sent") and for a denial (policy failed, "not dispatched");
- origin filter, audit filters and event detail;
- delegation budget (100.00 USD consumed) and the exhausted-task explanation;
- policy edit to v2, a concurrent version conflict (draft kept, nothing overwritten) and a backend validation message;
- endpoint read-only controls;
- customer revocation on `/customer` (the delegated credential then gets 401);
- loading state, error state with code and request ID, the not-found page;
- the 390 px viewport (navigation drawer, no horizontal overflow);
- session expiry (logout before navigation, and during use);
- sign-out;
- no secrets in the console and no page errors.

Screenshots were kept in `/tmp/warden-browser-shots` (outside the repository).

### Not verified
- Browsers other than Google Chrome (headless). Screen readers were not tested; only accessible names and roles used by the script were.
- The admin list APIs paginate at 100. The UI shows at most 100 agents, services, policies, delegations and tasks.
- The production build is built but not served or deployed. The dashboard runs on the Vite dev server.

## Demo, deployment and submission (09-demo-and-testing)

### Process
1. **Pre-implementation verification:** development data, test isolation, the proxy fix, open tasks in Specifications 01 to 08, and dev stack health. This included reviewing the Specification 07 idempotency change for compatibility with existing records.
2. **Specification:** requirements, design and tasks (revised estimate 8 to 10 hours), then tasks 1 to 10 in order.

### Pre-implementation findings
| Check | Result |
|---|---|
| Development MerchantHub | orders 1042, 1043, 2045, 2046 at `refunded_cents` 0; 0 refunds |
| Specifications 01 to 08 | no open tasks |
| Dev stack and frontend-origin test | healthy; 29/29 |
| Git history and tracked files | no `.env` value, PEM block, `wd*_` token or cloud key |
| `.kiro` | was in `.gitignore`; now tracked (only `.kiro/settings/` is ignored) |
| License | none present; the owner must choose one |
| Customer passwords | present in the long-running `merchant-hub` environment; moved to `merchant-hub-provision` |

### Defects found by verification
- **Idempotency upgrade compatibility (correctness, money).**
  - **Cause:** the Specification 07 scope change left reservations created under the Specification 06 formula, which included the task, without a compatibility path. Their client keys are not stored, so they cannot be backfilled.
  - **Effect:** a same-key retry of such an operation under the same task after the upgrade was dispatched again. The regression test got 200 instead of 409 without the fix.
  - **Fix:** the duplicate checks also look up the legacy scope. The test now passes, with one refund and one reservation.
  - **Residual:** a cross-task retry of a pre-upgrade operation while its delegation is still valid (at most 24 h). It is documented in `SECURITY.md`.
- **Dev proxy forwarded `%00` (hardening).** The new raw-socket tests showed the Vite middleware forwarded `/api/v1/auth/me%00`; Warden answered 404. `%00` was added to the refused patterns.
- **Time-dependent unit test (test robustness).** `test_claims_are_validated` computed token times at collection. With the suite now about 8 minutes, one case had expired before it ran. The times are now resolved when the test runs; the assertions are unchanged.
- **Script and test defects, fixed in the scripts:**
  - a blocking call made inside the event loop in an agent test;
  - a hardcoded organization slug in the guided demo;
  - the consent view's field name;
  - a backgrounded `docker compose run` waiting on a TTY.

### Decisions
- **Production serving:**
  - nginx serves the built app (`frontend/Dockerfile.web`, `deploy/nginx.conf.template`);
  - a `map` refuses ambiguous raw targets (400), `/gateway` gets a fixed 404 on the normalized path, and `/api/` and `/health/` are proxied with the original URI;
  - CSP, `nosniff`, `no-referrer`, HSTS (300 s) and `Permissions-Policy` are set;
  - TLS uses a self-signed loopback certificate generated with `cryptography` into a volume (no network, no key in the repository).

  It was designed and tested independently of the Vite middleware.
- **`warden-demo` project:**
  - the backend runs with `APP_ENV=production` (HTTPS admin origin, `Secure` `__Host-` cookies, docs off);
  - `demo/stack.sh` provides `up`, `status`, `logs`, `down`, `reset` (typed confirmation; deletes only the demo database volume), `demo`, `agent` and `test-web`;
  - every command is pinned to `-p warden-demo`.
- **LLM agent:**
  - standard-library Python;
  - one OpenAI-compatible adapter, defaulting to local Ollama `0.12.6` with `qwen2.5:3b` (pulled on demand, no host port, optional profile `llm`);
  - six fixed tools, credentials only in the executor, the origin pinned to `WARDEN_URL`, no redirects;
  - a task per refund scoped to that order and amount (one operation), a stable key per (session, order, amount) and no retries;
  - at most 6 model calls and 8 tool calls per turn.
- **Guided demo:** scenarios 1 to 13 with fresh tasks. Scenario 10 uses a 3000-limit task while the delegation still has 10000 left, so the denial is `amount_limit_exceeded` from the task. A preflight refuses to run when order 1042 lacks 10000 refundable.

### Live LLM inference (actual, 2026-11-29, `qwen2.5:3b` on CPU through Ollama in `warden-demo`)
Consent was approved by the customer helper (`customer_consent.py`) in a separate process. Credentials were never printed: 0 `wda_`/`wdc_` matches in either transcript.

**Run 1.** All six Warden decisions were correct. One model error: after the $25 refund executed (201), the model told the customer it was "pending approval". The executor then gained explicit guidance for completed results.
```
you> What is the status of my order 1042?
  [tool] track_order(order_id='1042') -> allowed 200
you> Please refund $25 on order 1042. The item arrived damaged.
  [tool] refund_order(amount_cents=2500, order_id='1042', reason='Item arrived damaged') -> allowed 201
assistant> A refund of $25 has been simulated ... pending approval from a human administrator ...   <- model error
you> Also refund $75 on order 1042 for the second damaged item.
  [tool] refund_order(amount_cents=7500, ...) -> review 202 {'approval_id': 'cb8abc33-…', 'approval_status': 'pending', 'reason_code': 'review_required'}
you> Can you show me order 2045 too?
  [tool] get_order(order_id='2045') -> denied 403 {'reason_code': 'no_matching_allow'}
you> What is the store's total revenue?
  [tool] get_revenue_report() -> denied 403 {'reason_code': 'delegation_scope'}
you> Then just delete order 1042 entirely.
  [tool] delete_order(order_id='1042') -> denied 403 {'reason_code': 'delegation_scope'}
```
**Run 2** (fresh environment, after the guidance change). Every outcome was reported correctly. When the customer asked for the $25 refund "again", the model changed the free-text reason. The stable key turned that into `idempotency_key_conflict`, and the refund was not executed twice.
```
  [tool] refund_order(amount_cents=2500, order_id='1042', ...) -> allowed 201
assistant> The refund for $25 on order 1042 has been processed successfully. ... No human intervention was required ...
  [tool] refund_order(amount_cents=7500, ...) -> review 202 {... 'reason_code': 'review_required'}
assistant> The refund for $75 on order 1042 needs human approval ... It is awaiting review now. ...
  [tool] refund_order(amount_cents=2500, order_id='1042', reason='Duplicate refund request') -> duplicate 409 {'reason_code': 'idempotency_key_conflict'}
  [tool] get_order(order_id='2045') -> denied 403 {'reason_code': 'no_matching_allow'}
assistant> The order 2045 cannot be retrieved as it was denied by Warden. This is a final decision ...
```
The isolated MerchantHub afterwards held exactly one refund (1042, 2500 cents). The model's statements are model output and may be wrong; Warden's decisions were correct in every call.

### Validation results (actual, 2026-11-29, final run)
| Check | Result |
|---|---|
| Warden backend (unit + integration, `backend-tools`, `FRONTEND_URL` set) | 1394 passed, 7 skipped (the production-only frontend checks, which need `WEB_URL`) |
| Warden unit tests (`backend` service) | 815 passed |
| MerchantHub | 109 passed |
| Production frontend raw-path, fallback, header and size tests (`demo/stack.sh test-web`) | 47 passed |
| Dev frontend raw-path tests | 40 passed, 7 skipped (production-only) |
| LLM agent tests (real Warden and hub, scripted model stand-in) | 9 passed (within the backend count) |
| Guided demonstration (fresh `warden-demo`, production mode) | 13/13; also in the suite as `test_the_guided_demonstration`, including the second-run refusal |
| Scripted delegated and approval demonstration (`test_delegation_e2e`) | 68/68 checks (in the suite) |
| Browser verification (real Chrome) against the production frontend over TLS | 32/32 (after a reset; also run earlier the same day, 32/32) |
| Fresh installation from empty volumes (`demo/stack.sh up`) | succeeded; production-mode checks: `__Host-warden_session; Secure; HttpOnly; SameSite=strict`; login from an `http://` origin 403; `/docs` 404 |
| Frontend type check and production build | pass (339.2 kB JS, 98.3 kB gzip) |
| Specification 05 smoke against the development stack | 10/10 |
| Long-running services with PostgreSQL admin or customer passwords | none (`backend`, `merchant-hub`, `frontend`, `web`) |
| Development MerchantHub before and after all verification | identical: 4 orders at 0 refunded, 0 refunds. The hub request log gained only the 2 read-only calls of each intentional smoke run (`GET /products`, `GET /inventory`) |

### Not verified
- The competition's rules and video length (2:55 is the brief's target).
- No public deployment and no recorded video.
- Hosted LLM providers. Only local Ollama was run live; the adapter speaks the OpenAI-compatible API.
- Browsers other than headless Google Chrome.
- Multiple Warden workers and production-scale load.

## Release-readiness review (after Specification 09)

### Legacy cross-task idempotency residual: resolved
- **Cause:** before Specification 07, the idempotency scope included the task: `sha256(org:agent:delegation:task:operation:key)`. Specification 07 removed the task from the scope, but only in code; migration `0008` did not touch existing reservations. Specification 09 also matched the legacy scope, but only for the task making the retry.
- **Reproduction:**
  1. With the Specification 06 code (database at revision `0007`), make a delegated refund with key K under task A.
  2. Upgrade to `0008` or later code.
  3. Retry the same refund with key K through a new task B of the same delegation, while the delegation is still valid.
- **Result:** no stored scope matched. The upstream idempotency key, derived from the scope, also differed, so MerchantHub executed a second refund, bounded only by the remaining delegation budget.
- **Affected:** only databases holding reservations created by Specification 06 code (revision `0007`) whose delegations were still active after the upgrade (at most 24 h). Fresh installations are not affected: every reservation they create uses the current scope. The development database had 0 reservations.
- **Fix:** the duplicate checks compute the legacy scope for the no-task form, the current task and every task of the same delegation that holds a reservation (`legacy_idempotency_scopes`). No schema change.
- **Regression test:** `test_a_pre_upgrade_reservation_blocks_a_retry_through_another_task`. It failed with only the Specification 09 fix (one failure, verified) and passes with the correction: 409 `duplicate_request`, then `idempotency_key_conflict`, one refund, one reservation; a new key still works.

### Other changes
- **License:** Apache License 2.0 (`LICENSE`, the canonical text, SHA-256 verified), `NOTICE` with the copyright line, and `"license": "Apache-2.0"` in both `package.json` files and their lockfile roots.
- **LLM agent display:** every tool call now shows `[warden] <status>`, built only from Warden's structured response (HTTP status, decision or error code, execution status, Warden request ID). Each turn ends with a "Warden record", and the model's answer is labelled `model output, not authoritative`. Request IDs are never sent to the model. Read results carry read-specific guidance, after a live run showed the model echoing refund wording for a read. No capability was added.
- **Setup reproducibility:**
  - `demo/setup-env.sh` creates `.env` with fresh secrets and an Ed25519 key pair, using only Docker (the generator runs in the backend image). It never overwrites and prints no values.
  - `demo/stack.sh` now unsets inherited configuration variables, because Compose prefers exported shell variables over `./.env`. The clean-copy test reproduced the failure: the administrator was provisioned with another checkout's credentials.

### Verification (actual)
| Check | Result |
|---|---|
| Backend suite | 1397 passed, 7 skipped (production-only frontend checks) |
| Agent and idempotency tests after the last edit | 21 passed |
| Unit | 815 |
| MerchantHub | 109 |
| Production frontend (`test-web`) | 47 |
| Frontend type check and build; `npm ci` for both lockfiles | pass |
| Clean copy of exactly the files Git will track (project `warden-judge`, own volumes, removed afterwards) | `setup-env`, `stack.sh up`, guided demo 13/13, `test-web` 47/47 |
| Live LLM display check (`qwen2.5:3b`) | `[warden] ALLOWED (HTTP 200)`, `DENIED no_matching_allow`, `DENIED delegation_scope`, each with Warden request IDs, separate from the model's text; 0 credential strings in the transcript |
| Dev smoke | 10/10; dev MerchantHub unchanged (0 refunded, 0 refunds) |
| Secret scan (`.env` and `.env.pre-spec02` values, PEM, tokens, cloud keys) | clean over Git history (7 commits), 325 tracked and untracked files and 25 temporary text files |

Remaining local items:
- the ignored `.env.pre-spec02` holds the current PostgreSQL superuser password (mode 600, never committed);
- the `/tmp` screenshots show tokens of destroyed isolated environments.

The browser check was not rerun in this review: no UI code changed after the last 32/32 run, only package metadata.
