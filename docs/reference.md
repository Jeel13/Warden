# Warden: detailed reference

This is the detailed per-feature reference kept from the specification-by-specification README. Start with the [README](../README.md).

Warden is an authorization gateway that lets external AI agents call a SaaS provider's existing REST APIs with constrained, revocable permissions. MerchantHub is a fictional demo upstream.

**Status: foundation, service registry, MerchantHub demo upstream, administrator authentication, agent credentials, a deterministic policy engine, the enforcing API gateway, and customer delegation with task-scoped budgets.** The Compose setup here is a **development environment**, not a production deployment configuration.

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
docker compose run --rm backend python -m app.cli seed                             # 6. demo organization, MerchantHub registry, demo agents and policies
docker compose run --rm merchant-hub-provision python -m merchant_hub.cli seed     # 7. MerchantHub demo data (the only service given the demo customer passwords)
docker compose run --rm admin-provision python -m app.cli provision-admin          # 8. administrator account (ADMIN_USERNAME / ADMIN_PASSWORD from .env)
```
After upgrading to Specification 06, run steps 4 to 7 again (Warden migration `0007`, MerchantHub `init-schema` adds the customer columns, `seed` sets the demo customer passwords where none is set and creates the refund execution control). Rerun `provision-databases --include-test-databases` once to create `merchanthub_e2e`.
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

Check with `docker compose ps`. The frontend proxies `/api` and `/health` to the backend. No CORS is configured. The gateway is served only on the backend origin (see Dashboard).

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

## Policy engine
The engine decides **ALLOW**, **DENY** or **REVIEW** for a request, from typed context and stored policies. It is deterministic and knows nothing about MerchantHub. It does not execute anything, there is no evaluation endpoint, and nothing calls it yet: the gateway specification will build the context from authenticated and trusted sources. An agent can never submit a context.

**Architecture.** `backend/app/policies/`: the pure core (`domain`, `fields`, `context`, `definition`, `endpoint_check`, `evaluator`, `strictjson`) imports only the standard library and itself (a test checks the imports), and does no I/O, logging or authentication. `models`, `service`, `schemas`, `router` and `demo_seed` handle persistence, validation, the API and seeding. Policy rows are loaded with `load_policies()` and converted to pure objects by the same parser that validates writes.

**Policy language** (JSON). A policy has a `target` and `rules`:
```json
{"target": {"agent_ids": ["<uuid>"], "operation_ids": ["orders.refund"], "agent_type": "delegated"},
 "rules": [
   {"id": "owned-order", "effect": "allow",
    "conditions": [{"field": "resource.owner_id", "op": "eq", "value_from": "principal.delegated_user_id"}]},
   {"id": "large-refund-review", "effect": "review",
    "conditions": [{"field": "request.body.amount_cents", "op": "gt", "value": 5000}]}]}
```
- `agent_ids` and `operation_ids` are explicit lists (no wildcards). `agent_type` only restricts, it never selects agents.
- Operators: `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `exists`. Ordering operators take integers only. `in` and `not_in` take 1 to 50 scalars of one type. `exists` takes `true` or `false`. `value_from` (comparison operators only) names a trusted field.
- Fields: `principal.agent_id|agent_type|organization_id|delegated_user_id`, `action.operation_id|method`, `resource.type|id|owner_id`, `resource.attributes.<n>`, and the agent-controlled `request.path.<n>`, `request.query.<n>`, `request.body.<n>`. Nothing else, and nothing deeper.
- Conditions are ANDed in order with short-circuiting. An empty list is an explicit unconditional rule. There are no expressions, regular expressions or function calls.
- Limits: 20 rules, 10 conditions per rule, 50 list items, 128 character strings, integers within ±10^12, 16 KiB per definition. Comparisons are strict: `"5000"`, `true` and `5000.0` never equal or compare with the integer 5000.
- At write time the definition is checked against the registered endpoints: body fields must exist in the operation's `request_schema` with the right type, path fields must exist in the template, and `resource.*` fields need a `resource_context`. A policy's rules apply to all of its operations, so group operations by their fields.

**Decision order.** (1) invalid context, a missing or unsatisfied hard boundary (organization, agent scope, customer entitlement), a delegation or task failure: DENY. (2) any matching `deny` rule: DENY. (3) no matching `allow` rule: DENY (`no_applicable_policy` or `no_matching_allow`). (4) a matching `review` rule: REVIEW. (5) otherwise ALLOW. `review` rules never grant access. Disabled policies and other organizations' policies never apply. Delegated agents always need verified delegation (customer identity, entitlement boundary, operation within the delegation), independent agents never have one, and a task, when required, must be verified and in scope. A missing field is an error, not null or false, except under `exists`. Any evaluation error denies the whole request (`evaluation_error`). Results carry the decision, a stable reason code, a fixed explanation, the matched rules (policy ID, version, rule ID, effect, in deterministic order) and review requirements. They never contain resource values.

**Management API** (`/api/v1/policies`, administrator session, origin and CSRF for mutations): `POST`, `GET`, `GET /{id}`, `PATCH /{id}`, `POST /{id}/disable`, `POST /{id}/enable`. Bodies must be strict JSON (duplicate keys are rejected). Mutations carry `expected_version`: a stale one returns 409 `version_conflict`, and concurrent updates are serialized by a row lock. Every effective change (including enable and disable) bumps `version` by one. A change that changes nothing does not. Policies are never deleted. Errors use the standard envelope, with an extra `detail` such as `rules[0].conditions[1].op` for `invalid_policy` and `invalid_reference` (it never echoes input). Each mutation writes an `audit_events` row in the same transaction, with the full definition in `details`, so every version can be reconstructed from the audit log. There is no revision table.

**Demonstration policies.** `seed` also registers the agents `Inventory Scout` (independent) and `Shopping Assistant` (delegated) if absent, and five policies: Inventory Scout may `products.read` and `inventory.read`; Shopping Assistant may `products.read`, may `orders.read` and `orders.tracking` for orders it owns (`resource.owner_id` equals the delegated customer), may `orders.refund` for owned orders with REVIEW above 5000 cents, and is explicitly denied `orders.delete`. Everything else is denied by default. Policies target the agents' IDs. The seed issues no credentials and creates no delegations, tasks or customers. Existing agents or policies that differ are reported as drift (exit 3) and never modified. An administrator disabling a policy is not drift. Issue a credential for a demo agent with the credentials API when you need one.

## API gateway
`/gateway/{service_slug}/{path}` (methods `GET`, `POST`, `PUT`, `PATCH`, `DELETE`) is Warden's data plane. It is served on the backend port (`http://127.0.0.1:8000`). The Vite dev server does not proxy `/gateway`.

**Pipeline** (`backend/app/gateway/pipeline.py`), stopping at the first failure:
1. Authenticate `Authorization: Bearer wda_...` with the agent authenticator. Admin cookies never count. Failures are 401 `invalid_credential`, logged to `warden.security` only (no organization is known).
2. Record the request in `api_requests` and commit (503 and no further processing if that fails).
3. Validate the **raw** ASGI `raw_path` bytes: ASCII, at most 640 bytes, `/gateway/<slug>/<path>` with no `%`, `\`, `;`, `?`, `#`, control characters, empty, `.` or `..` segments, or trailing slash. A missing `raw_path` or a non-empty `root_path` fails closed. The decoded path and framework path parameters are never used.
4. Resolve the service (organization of the agent only) and the registered endpoint. Unknown and disabled services and endpoints all return the same 404. A wrong method returns 405.
5. Validate the request: no query parameters (none are registered, so any query is 422 `invalid_query`). Operations with a `request_schema` need exactly one `Content-Type: application/json`, a body of at most 8 KiB, parsed strictly (duplicate keys, NaN and bad UTF-8 rejected) and validated against the stored subset with exact types. Operations without one reject any body. A client `Idempotency-Key` must be 16 to 64 URL-safe characters.
6. Load the agent's enabled policies and its current status, and compute the hard boundaries from that state: organization (agent, service, endpoint and every policy in one organization) and agent scope (agent active). Delegated agents get a required, unverified delegation and an unsatisfied customer-entitlement boundary, because no verified delegation exists yet. They are denied `delegation_required` before any upstream call. Tasks are not applicable to any operation yet.
7. Deny early, without any upstream call, if the outcome cannot depend on the resource (no applicable policy, boundary, delegation or task failure).
8. Fetch trusted context for endpoints with a `resource_context`: `GET <configured origin><context_path>` with the service credential. The response must be a bounded JSON object whose `resource_type` and `resource_id` match the request. Ownership and attributes come only from it. A 404 is shown to the agent exactly like an unauthorized request (`no_matching_allow`). Other failures deny with `context_unavailable` or `context_invalid`.
9. Evaluate with the deterministic engine, then persist the decision, evidence (policy IDs, versions, rule IDs, effects) and, for ALLOW, the dispatch intent (`dispatching`), with a `gateway.decision` audit event, in one transaction. If that fails nothing is sent (503).
10. DENY returns 403 `access_denied` with `reason_code` and `explanation`. REVIEW returns 202 with a pending approval (see Human approvals). Nothing is sent and nothing is reserved. A corrupt stored policy or unavailable dependency denies (`policy_unavailable`).
11. ALLOW: re-check that the stored origin equals `MERCHANTHUB_BASE_URL`, render the upstream path from the registered template and validated parameters, and send the validated body (canonical JSON) with constructed headers only. No database transaction is open during the call.
12. Record the outcome with its audit event and return the upstream status and JSON body with only `Content-Type` and `X-Request-ID` headers.

**Upstream controls.** One shared `httpx.AsyncClient`: redirects off, `trust_env=False` (no proxy or certificate environment), connect and pool timeouts of 2 s, the service's `timeout_ms` for reads and writes, a wall-clock bound, at most 20 connections, response bodies capped at 64 KiB (context 16 KiB) while streaming, no `Content-Encoding`, JSON only, 3xx never followed or passed on. Outgoing headers are built from scratch: `Authorization: Bearer <MERCHANTHUB_SERVICE_CREDENTIAL>`, `Accept`, `Accept-Encoding: identity`, `User-Agent`, `X-Warden-Agent-Id`, `X-Warden-Organization-Id`, `X-Warden-Request-Id`, `Content-Type` with a body, and for mutating methods `Idempotency-Key`. That key is derived from the agent's key (namespaced by organization and agent) or the request ID, so it is stable for retries of the same request. No customer identity is sent for independent agents. Nothing is retried automatically.

**Execution states** (`api_requests.execution_status`): `not_dispatched` (rejected, denied or review), `dispatching` (intent persisted, call in flight, or outcome not recorded), `confirmed_response` (a response arrived, `upstream_status` set), `failed_pre_dispatch` (provably not sent: connection refused, connect or pool timeout, origin check failed), `unknown` (sending began, then a timeout or reset). A timeout is never recorded as "not executed". If the outcome cannot be recorded, the row stays `dispatching` and the agent gets 500 `outcome_unrecorded` with `execution_status: unknown`. There is no automatic reconciliation.

**Audit.** `gateway.request_rejected`, `gateway.decision` (with evidence in `details`), `gateway.executed`, `gateway.execution_failed` and `gateway.execution_unknown`, actor the agent. Credentials, cookies, the service credential and request bodies are never logged or audited. Logged paths are truncated to 200 characters.

**Configuration.** `MERCHANTHUB_SERVICE_CREDENTIAL` is now required by Warden as well as MerchantHub (32+ characters, not a placeholder). It is sent only to the configured origin.

**Demonstration.** `demo/agents/gateway_smoke.py` is a scripted client, not an autonomous agent. It signs in as the administrator, issues 5-minute credentials for the seeded agents, calls the gateway, revokes the credentials and prints one line per call (never the credentials):
```sh
set -a; . ./.env; set +a
docker compose run --rm -e ADMIN_USERNAME -e ADMIN_PASSWORD -v "$PWD/demo/agents:/demo:ro" backend python /demo/gateway_smoke.py
```
Expected: Inventory Scout reads products and inventory (200) and is denied orders, order deletion and revenue (403 `no_applicable_policy`). Shopping Assistant is denied everything (403 `delegation_required`). Both get 401 after revocation.

## Customer delegation and task grants
Shopping Assistant (a delegated agent) can act for a MerchantHub customer only after that customer signs in and consents, and only within the consented scope, a short-lived task, and atomic budgets. Independent agents are unchanged. REVIEW returns 202 with a pending approval (see Human approvals). This is a minimal demonstration of consent and identity federation. It is not an OAuth 2.0 or OpenID Connect implementation and makes no compliance claim.

**Identity.** MerchantHub owns customers, their scrypt-hashed passwords (seeded from `MERCHANTHUB_DEMO_CUSTOMER_00x_PASSWORD`, never committed or logged), status, entitlements and ownership. Warden stores only the trusted issuer and subject (`external_users`). The browser signs in through Warden's narrow `/api/v1/customer/login` route. Warden forwards the username and password once to MerchantHub's private `POST /internal/identity/assertions` and never stores or logs them. MerchantHub returns a 60-second Ed25519-signed JWT (`MERCHANTHUB_IDENTITY_SIGNING_KEY`, separate from the service credential). Warden verifies it with only the public key (`MERCHANTHUB_IDENTITY_VERIFY_KEY`):
- algorithm exactly `EdDSA`;
- issuer and audience;
- expiry, issuance time and a lifetime of at most 120 s;
- subject format;
- a single-use `jti`;
- the purpose;
- binding to the exact consent session.

Customer sessions use their own HttpOnly, SameSite=Strict cookie, prefix and CSRF token, separate from administrator sessions and agent credentials.

**Credential purposes.** `independent` (independent agents), `bootstrap` (delegated agents, from the admin API; no business access), `delegated` (from code exchange, bound to a delegation), `task` (from a task grant, bound to the task and its delegation). Existing credentials were migrated by agent type. Every authentication re-checks the parent delegation and task (active, unexpired, same agent). Child credentials never outlive their parent.

**Consent flow.**
1. The agent's bootstrap credential calls `POST /api/v1/agent/delegation-requests` with `service_slug`, `operations`, optional `resource_constraints` (for example `{"order": ["1042"]}`), `limits` (`budget_cents`, `max_amount_cents`, required for budget-consuming operations) and `ttl_seconds` (at most 24 h). Operations must be registered and granted to the agent by an enabled allow policy (the ceiling). The response has a `consent_url` (`CONSENT_URL_BASE` + ID).
2. The customer opens it (`/consent/{id}` in the frontend), signs in, sees the exact agent, service, operations, restrictions, limits and lifetime, and approves or rejects the whole scope. The approval sends the displayed `scope_hash`. Warden fetches the customer's current entitlements and refuses (409 `entitlement_insufficient`) unless every operation is entitled.
3. The agent polls `GET /api/v1/agent/delegation-requests/{id}` with the same bootstrap credential. Once approved, each read mints a fresh single-use, 60-second authorization code (only its hash is stored). `POST .../exchange` with the code, under a row lock, issues the delegated credential once. Replays, other credentials, other agents, rejected and expired sessions all get 400 `invalid_grant`.

**Tasks.** With the delegated credential, `POST /api/v1/agent/task-grants` creates a task that can only narrow the delegation:
- operations must be a subset;
- parent resource constraints must be kept or narrowed;
- limits may not exceed the parent's limits or its remaining budget.

A task has a `max_budget_operations` count and lasts 15 minutes by default (60 at most, never past the delegation). It returns a task credential once. `POST /api/v1/agent/task-grants/{id}/complete` ends it. Which operations need a task, and which body field is their budget amount, is trusted configuration in `endpoint_controls`. The seed creates it for `orders.refund`: task required, `amount_cents`, and MerchantHub's no-effect statuses.

**Gateway.** For delegated agents the pipeline loads the delegation and task from the credential and checks:
- agent, service, status and expiry;
- operation scope and resource constraints;
- the customer's current entitlements, from MerchantHub on every request. Unavailable entitlements deny with `entitlement_unavailable`.

These become the evaluator's delegation, entitlement and task inputs. No flag is assumed. Delegated requests on resources owned by someone else are denied, and look like `no_matching_allow`. Verified delegated requests send `X-Warden-Customer-Id` with the verified subject. Nothing from the agent's headers is used. Policies still decide: a delegation is only an upper boundary.

**Budgets and idempotency.** Budget-consuming delegated requests need an `Idempotency-Key`. After ALLOW, one transaction does the following, then commits before anything is sent:
- locks the delegation and then the task;
- re-checks the credential, agent, delegation and task;
- checks the key: same key and request gives 409 `duplicate_request`, same key with a different request gives 409 `idempotency_key_conflict`;
- checks `max_amount`, both budgets and the task's operation count;
- increments the counters;
- inserts the `budget_reservations` row and the dispatch intent;
- records the audit events.

Outcomes:
- a 2xx response consumes the reservation;
- `failed_pre_dispatch` or a response status MerchantHub's contract defines as no-effect releases it (counters returned);
- timeouts, resets, 5xx responses, invalid responses and outcome-recording failures keep it (`unknown` or `reserved`).

REVIEW and DENY never reserve. REVIEW is still checked for budget eligibility first, and an approved request reserves only when it executes. New tasks never replenish the delegation budget. There are no retries, no reconciliation and no exactly-once claim.

**Revocation.** Customers (`/customer` page, or `POST /api/v1/customer/delegations/{id}/revoke`) and administrators (`POST /api/v1/delegations/{id}/revoke`, `POST /api/v1/task-grants/{id}/revoke`) revoke. Revoking a delegation revokes its tasks and every child credential for subsequent requests. Already dispatched operations are not recalled.

**Demonstration.** `demo/agents/delegated_demo.py` (a scripted client, not an autonomous agent) runs the whole scenario over HTTP: bootstrap denial, consent, owned and other orders, inventory and revenue denial, task-required refund denial, a task refund of 2500, operation exhaustion, limit and budget denials, out-of-task resources, completion and revocation, and the approval scenarios described under Human approvals. It performs real (simulated) refunds, so it runs against the isolated test stack in `tests/integration/test_delegation_e2e.py` (a real Warden and a real MerchantHub on `merchanthub_e2e`), never against the development data. The browser consent page can be tried on the development stack by rejecting a request, which leaves no delegation.

## Human approvals
A REVIEW decision creates a persistent approval and returns **202** with `request_id`, `approval_id`, `status: pending`, `reason_code`, `expires_at`, `status_url` and `existing`. Nothing is dispatched and no budget is reserved. An administrator approves or rejects it. On approval Warden revalidates everything and executes the stored request at most once, synchronously, inside the approve call. There are no workers, queues, retries, notifications or transferable approval tokens.

**States.** `pending`, then `rejected`, `expired`, `invalidated`, or `executing` followed by `executed`, `failed` or `unknown`. The lifetime is 5 minutes, capped at the credential, delegation and task expiry. Expiry is lazy: a pending approval past `expires_at` is shown as `expired` and becomes `expired` when someone tries to approve it.

**Binding.** The approval stores the validated request (operation, method, path parameters, canonical body, client idempotency key), the agent, credential, delegation and task, the policy snapshot (the IDs and versions of the policies that applied) and the review requirements, with a SHA-256 hash over all of them. Decisions accept only an optional `note` (at most 500 characters). Any other field is rejected, so the administrator can't change the amount, the order or the budget. A stored request whose hash no longer matches is invalidated (`integrity`).

**Execution.** Approve runs the normal gateway pipeline again from the stored request. It reloads the credential by ID (it must still be valid), resolves the endpoint, revalidates the body against the current schema, reloads delegation, task and current customer entitlements, fetches fresh trusted context, and evaluates current policies. Execution is refused, and the approval invalidated with a reason, when:
- the credential, delegation or task was revoked, completed or expired (`credential_revoked`, `credential_expired` and similar);
- the evaluation is now DENY (its reason code, for example `boundary_customer_entitlement` or `no_matching_allow` after an ownership change);
- the set of applicable policy versions differs (`policy_changed`);
- the current review requirements are not a subset of the approved ones (`review_changed`);
- the budget is no longer sufficient (`budget_exceeded`, `task_operations_exhausted`).

Otherwise one transaction locks the approval, then the delegation, then the task. It re-checks that the approval is still pending and unexpired, reserves the budget, records a new execution request (`execution_request_id`; the original REVIEW record is never rewritten), sets `executing` and writes `approval.approved` and `approval.execution_claimed`. A concurrent approve or reject finds the row no longer pending and gets 409 `invalid_transition`. The dispatch and its settlement are the same as for an ALLOW. A 2xx response gives `executed` (reservation consumed). A confirmed no-effect response gives `failed` (released). A timeout, reset or 5xx gives `unknown` (reservation retained). An `unknown` or `executing` approval is never reclaimed or retried. If the outcome cannot be recorded, the approval stays `executing` and the approve call returns 500 with the approval view.

**Idempotency.** For budget-consuming requests the approval uses the reservation's idempotency scope (organization, agent, delegation, operation, client key). Other requests with an `Idempotency-Key` use a scope of organization, agent, delegation and key. A partial unique index allows one `pending`, `executing`, `executed` or `unknown` approval per scope. The same key with the same request returns the existing approval (202, `existing: true`). A different request gets 409 `idempotency_key_conflict`. After execution, the original request gets 409 `duplicate_request` from the reservation. Without a key, every REVIEW creates a new approval.

**APIs.** Administrator, session and CSRF required, own organization only:
- `GET /api/v1/approvals?status=&limit=&offset=`
- `GET /api/v1/approvals/{id}`
- `POST /api/v1/approvals/{id}/approve`
- `POST /api/v1/approvals/{id}/reject`

The requesting agent can call `GET /api/v1/agent/approvals/{id}` with the same agent's credential. For a delegated approval, the credential must belong to the same delegation, so bootstrap credentials and other agents get 404. The agent view omits the deciding administrator and the note. Every transition writes an audit event (`approval.created`, `approval.approved`, `approval.rejected`, `approval.execution_claimed`, `approval.executed`, `approval.failed`, `approval.unknown`, `approval.invalidated`, `approval.expired`).

**Page.** Signed-in administrators get an **Approvals** tab showing the pending count, a status filter, a paginated list, details including the refund amount and currency, and a note that the snapshot is revalidated before execution. It has Approve and Reject buttons that are disabled while a decision is in flight. Migration `0008_approvals` adds the table.

**Demonstration.** `demo/agents/delegated_demo.py` now also runs 16 numbered approval scenarios against the isolated stack, for example:
- a 2500 refund that executes directly, and a 7500 refund that returns 202;
- a repeated request that returns the same approval, and a modified request that gets 409;
- administrator approval and execution, with duplicate approvals and repeats that don't execute again;
- rejection, expiry (a 60-second task, so the demo waits about a minute), task revocation, task completion, a policy edit, insufficient task budget and delegation revocation, none of which executes;
- an unchanged independent agent.

It runs in `tests/integration/test_delegation_e2e.py` (68 checks), never against the development data, because it performs real refunds and edits a policy description (then restores it, which leaves the version two higher).

## Dashboard
The frontend (http://127.0.0.1:5173) is a dark administration dashboard over the existing APIs, with real data only.

**Pages.** A persistent sidebar links to:
- **Overview:** counts, activity chart, decision distribution, recent requests and pending approvals. It polls every 15 s.
- **Requests:** the explorer and the authorization request inspector.
- **Approvals.**
- **Audit logs.**
- **Agents:** registration, lifecycle, and credentials (issue and revoke).
- **Services:** endpoints, with read-only schemas, trusted context and execution controls. Service name, enabled and timeout can be edited, and so can endpoint enabled and risk level.
- **Policies:** list and detail, a JSON editor with `expected_version` conflict handling, and enable/disable.
- **Delegations and Task grants:** inspection, the budget split and revocation.

Every page has a URL, so refresh and deep links work. Filters live in the query string. A 401 from any admin API returns to sign-in with "session expired" and keeps the URL. The customer pages (`/consent/{id}`, `/customer`) stay separate, outside the admin shell.

**Client-side secrets.** Issued credentials appear once, in the issuance dialog, with a copy action. They live only in component state. Nothing is written to localStorage, sessionStorage or URLs, and the browser check verifies this.

**Read APIs (administrator session, own organization):**
- `GET /api/v1/dashboard/summary?window=24h|7d|30d`
- `GET /api/v1/dashboard/activity?window=24h|7d|30d`
- `GET /api/v1/gateway-requests` with filters `agent_id`, `service_id`, `operation_id`, `decision` (`ALLOW|DENY|REVIEW|none`), `execution_status`, `origin`, `since` and `until`
- `GET /api/v1/gateway-requests/{id}`
- `GET /api/v1/audit-events` with filters `event_type`, `category`, `actor_type`, `actor_id`, `target_type`, `target_id`, `request_id`, `operation_id`, `decision`, `since` and `until`
- `GET /api/v1/audit-events/{id}`
- `GET /api/v1/delegations/{id}/budget`
- `GET /api/v1/task-grants/{id}/budget`

Lists take `limit` (1 to 100) and `offset`. Times must be ISO 8601 with a time zone, `since < until`, at most 90 days apart. Invalid filters return 422. The endpoint list also returns a read-only `execution_control`. No request or response body, token, hash or service credential is returned. Secret-looking keys in audit data are redacted on read as well as at write.

**Metric semantics.**
- *Original requests* are authenticated agent submissions (`api_requests.origin = 'agent'`). Unauthenticated requests are not recorded.
- *Approval executions* (`origin = 'approval_execution'`) are the records created when an administrator approves. They are counted separately and never as new submissions. A REVIEW stays a REVIEW in the counts after approval.
- *Allowed*, *denied* and *review required* count recorded decisions in the window.
- *Rejected* counts requests that ended before any decision: invalid path, unknown endpoint, or validation.
- The window is bucket-aligned UTC. 24h means this hour and the 23 before it. 7d and 30d are whole UTC days.
- The other counts are current state, not windowed:
  - *Unknown outcomes*: `execution_status = 'unknown'`, either origin. Shown in amber as possibly executed, never as failures.
  - *Unrecorded outcomes*: requests still `dispatching` after 5 minutes.
  - Pending approvals that have not expired.
  - Active agents.
  - Registered and enabled services.
  - Active delegations and tasks, meaning status active and not expired.
- No percentages are computed beyond the shares of the shown counts, and there are no trends.

**Authorization trace.** Each gateway request records a bounded trace in `api_requests.trace` (migration `0009`):
- **Stages:** authentication, organization, resolution, validation, delegation, entitlement, resource, task, policy, budget, approval, dispatch.
- **States:** passed, failed, review, pending, not applicable or unknown. A stage is only recorded at points the existing pipeline reaches.
- **Failures:** a failure marks exactly one stage, chosen by its reason code or by the stage in progress.
- **Display:** unrecorded stages after a stopping point show as *not reached*. Other unrecorded stages show as *unknown*, never as passed.
- **Historical requests** recorded before `0009` have no trace, and the inspector says so.

The evaluator is unchanged.

**Gateway and the frontend origin.** The gateway stays on the backend origin (http://127.0.0.1:8000/gateway/...). Vite's development proxy resolves dot segments, including percent-encoded ones, before Warden could validate the raw path. Before Specification 08, `/api/../gateway/...` could reach the gateway through the `/api` proxy rule in normalized form. The Vite server now has a middleware that runs before its proxy:
- it refuses any path with dot segments, encoded dots or slashes, or backslashes (400);
- it answers every path that resolves to `/gateway` with a fixed 404 JSON response pointing to the backend origin.

Neither is forwarded. `tests/integration/test_frontend_origin.py` checks this against the running frontend.

**Browser verification.** `demo/browser/check.mjs` drives the installed Google Chrome through `playwright-core` against an isolated Compose project. That project has its own database volume, MerchantHub and Warden on ports 15173 and 18000, so its refunds never touch development data:
```sh
demo/browser/stack.sh up                       # isolated project "warden-browser" (provisioned, migrated, seeded)
(cd demo/browser && npm install && set -a && . ../../.env && set +a && \
  CUSTOMER_PASSWORD="$MERCHANTHUB_DEMO_CUSTOMER_001_PASSWORD" node check.mjs)
demo/browser/stack.sh down                     # removes only the isolated project and its volume
```

## Tests
Rebuild after code changes (`docker compose build`). Images copy the source and do not bind-mount it.
```sh
# Create the test databases once (needs admin credentials, so it runs in the tools service)
docker compose run --rm backend-tools python -m app.cli provision-databases --include-test-databases

# Warden: unit and integration. Test databases are reset with the runtime role. Delegated end-to-end tests
# start a real MerchantHub in-process on the isolated merchanthub_e2e database (mounted from demo/merchant_hub).
# Includes the role-isolation tests, which need admin credentials, so use backend-tools.
docker compose run --rm -e APP_ENV=test -e POSTGRES_DB=warden_test backend-tools pytest

# Warden unit tests only (no PostgreSQL, no admin credentials)
docker compose run --rm backend pytest tests/unit

# MerchantHub (uses merchanthub_test)
docker compose run --rm merchant-hub-test

# Frontend origin (needs the running Compose frontend)
docker compose run --rm -e APP_ENV=test -e POSTGRES_DB=warden_test -e FRONTEND_URL=http://frontend:5173 backend-tools pytest tests/integration/test_frontend_origin.py
# Frontend type check and build
docker compose run --rm --no-deps frontend sh -c 'npm run typecheck && npm run build'
```
Integration tests refuse to run unless the database is `warden_test` (`APP_ENV=test`) or `merchanthub_test`.

## Dependencies
Python dependencies are pinned in `backend/requirements.txt`, `backend/requirements-dev.txt` and `demo/merchant_hub/requirements*.txt`. The direct dependencies are listed in the `*.in` files. Node dependencies are locked in `frontend/package-lock.json` (install with `npm ci`).

## Current limitations
- Mounted routes: health, administrator authentication, agents and credentials, registry, policies, the gateway, agent control APIs, customer sign-in and consent, administrator delegation and task views, approvals.
- The gateway supports no query parameters. Unknown outcomes, retained reservations and approvals left `executing` or `unknown` are recorded but not reconciled.
- Approvals have no notifications, approval chains, multi-approver rules or delegation of approval rights. Execution is synchronous in the approve request. Expired approvals are marked lazily, not by a background job.
- The customer password passes through Warden on its way to MerchantHub (not stored or logged). Demo customer passwords are present in the MerchantHub container environment for its seed.
- `endpoint_controls` has no management API (created by the seed). One trusted identity provider is configured through settings.
- The gateway is served only on the backend origin. The Vite dev server answers `/gateway/...` with a fixed 404 JSON response and refuses ambiguous paths. Raw-path preservation through its proxy cannot be guaranteed.
- The dashboard has no service or endpoint creation, no changes to resource contexts, schemas or execution controls, and no policy simulator. Administrator list APIs for agents, services, policies, delegations and tasks are capped at 100 rows in the UI, and the delegation and task lists are oldest first.
- Approvals list polling (10 to 15 s) is the only live update. There are no WebSockets or notifications. The development frontend is the Vite dev server, not a production build deployment.
- Agent authentication failures are not audited yet (the gateway specification decides volume and context). Duplicate JSON keys are not rejected on administrator requests.
- `resource_context` and `request_schema` cannot be changed after endpoint registration.
- The login limiter is in-process and resets on restart.
- Policies cannot target by agent type alone, use wildcards or arbitrary expressions. There is no policy simulator, no policy editor page and no separate revision table (the audit log holds the history).
- Policies are not re-validated when an endpoint changes, because endpoints cannot be deleted and their security-sensitive fields cannot be changed through the API.
- No MerchantHub reset command, no OpenAPI import.
- No CI/CD and no production deployment configuration. Images are development images that include test tooling.
- Not production ready.

See `docs/kiro-usage.md` for how this was built and the recorded validation results.
