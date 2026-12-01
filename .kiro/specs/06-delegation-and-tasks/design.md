# Design — Customer delegation and task-scoped authorization

## 0. Compatibility review and revised estimate
| Finding | Consequence |
|---|---|
| The pipeline builds an unverified delegation for every delegated agent and computes boundaries in `_context`. | `_context` takes a `DelegatedAuthority` input (verified facts) and the entitlement result. The evaluator is unchanged. |
| `RequestRecorder.decision` commits the decision and audit event. | A new `decision_with_reservation` does the reservation inside the same transaction. |
| `authenticate_agent` reads credential and agent only. | It also joins delegation and task to enforce parent state on every request. |
| Credentials have no purpose. | Migration with a data step by agent type. |
| The registry has no per-operation execution controls, and the seed never modifies existing rows. | A new `endpoint_controls` table, which the seed can create without modifying existing records. |
| MerchantHub has no customer authentication and `init-schema` only creates missing tables. | `init-schema` also runs `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` for the new customer columns. `seed` sets password hashes only where none exists. |
| Real refunds must not touch development data, and the Compose MerchantHub uses that data. | Integration and demo runs start a real MerchantHub server in-process inside `backend-tools` on an isolated `merchanthub_e2e` database (the MerchantHub package is mounted read-only). Warden talks to it over real HTTP. |
| The upstream origin is fixed by `MERCHANTHUB_BASE_URL`. | Tests point a copy of the settings at the in-process MerchantHub. |

Revised estimate: about 7 to 9 hours (identity federation, consent UI and the isolated real-MerchantHub harness are more than the 4 to 6 hour target). No security requirement is reduced.

## 1. Modules
```
backend/app/delegation/
  models.py        ExternalUser, UsedAssertion, ConsentSession, CustomerSession, Delegation, TaskGrant,
                   EndpointControl, BudgetReservation
  scope.py         pure: Scope (operations, constraints, limits), parse and canonicalize, scope_hash,
                   narrows(parent, child), constraint_allows(resource_type, resource_id)
  assertions.py    JWT verification (PyJWT, EdDSA only)
  identity_client.py  MerchantHub calls: assertion request, entitlements fetch (UpstreamClient)
  customer_auth.py customer sessions, cookie, CSRF, dependencies
  service.py       DelegationService: requests, consent decisions, code mint and exchange, tasks, revocation
  budget.py        reservation and settlement SQL
  router_agent.py, router_customer.py, router_admin.py
backend/migrations/versions/0007_delegation.py
```

## 2. Customer login and consent sequence
```
agent(bootstrap) -> POST /api/v1/agent/delegation-requests  -> {id, consent_url, status: pending}
customer browser -> /consent/{id} (Vite page)
   POST /api/v1/customer/login {consent_session_id, username, password}  (Origin checked, rate limited)
     Warden -> MerchantHub POST /internal/identity/assertions {username, password, purpose, consent_session_id}
     MerchantHub: scrypt verify -> JWT {iss, aud, sub, iat, exp(+60s), jti, purpose, cs}
     Warden: verify JWT, insert jti, upsert external user, create customer session (cookie, CSRF)
   GET  /api/v1/customer/consents/{id}       -> exact scope, scope_hash
   POST /api/v1/customer/consents/{id}/approve {scope_hash}  (Origin + CSRF)
     Warden -> MerchantHub entitlements (current) -> tx: delegation + session approved + audit
agent(initiating credential) -> GET /api/v1/agent/delegation-requests/{id} -> {status: approved, code (once)}
agent -> POST /api/v1/agent/delegation-requests/{id}/exchange {code} -> delegated credential (once)
```
The code is minted on authenticated retrieval rather than at approval, so its plaintext never has to be stored or shown in the browser. Only its hash is kept. A new retrieval replaces the previous code. After exchange no further code is minted.

## 3. Data model (revision `0007_delegation`)
```
external_users(id, organization_id, issuer, subject, created_at; unique(org, issuer, subject), unique(org, id))
used_assertions(jti text pk, expires_at)
consent_sessions(id, organization_id, agent_id, credential_id, service_id, scope jsonb, scope_hash,
  requested_ttl_seconds, status pending|approved|rejected|exchanged, external_user_id null,
  delegation_id null, code_hash null, code_expires_at null, expires_at, created_at, decided_at null;
  fk (org, agent) agents, fk (org, service) services, fk credential, fk (org, external_user)...)
customer_sessions(id, organization_id, external_user_id, consent_session_id null, token_hash unique,
  created_at, expires_at, revoked_at)
delegations(id, organization_id, agent_id, service_id, external_user_id, consent_session_id, operations jsonb,
  resource_constraints jsonb, budget_cents int null, budget_used_cents int default 0, max_amount_cents int null,
  status active|revoked, expires_at, created_at, revoked_at, revoked_by text null;
  check (budget_used_cents >= 0 and (budget_cents is null or budget_used_cents <= budget_cents)))
task_grants(id, organization_id, agent_id, delegation_id, service_id, operations, resource_constraints,
  budget_cents, budget_used_cents, max_amount_cents, max_budget_operations, budget_operations_used,
  status active|completed|revoked, expires_at, created_at, completed_at, revoked_at; same counter checks)
endpoint_controls(id, organization_id, endpoint_id unique, requires_task bool, budget_field text null,
  no_effect_statuses jsonb)
budget_reservations(id, organization_id, api_request_id unique, delegation_id, task_grant_id null,
  amount_cents > 0, idempotency_scope unique, request_hash, status reserved|consumed|released|unknown,
  created_at, settled_at)
credentials + purpose, delegation_id, task_grant_id (checks as R3.1)
api_requests + delegation_id, task_grant_id, reservation_id
```
Constraints are composite `(organization_id, id)` foreign keys throughout.

## 4. Scope
```json
{"operations": ["orders.read", "orders.refund"], "resource_constraints": {"order": ["1042"]},
 "limits": {"budget_cents": 20000, "max_amount_cents": 20000}}
```
Canonical form sorts operations, constraint types and identifiers. `scope_hash = sha256(canonical json)`. A child narrows a parent when its operations are a subset, every parent constraint type is present in the child with a subset of identifiers (the child may add types), and each limit is at most the parent's (a parent limit absent means none is allowed for budget-consuming operations). A constraint applies to an endpoint whose `resource_context.resource_type` is constrained: the resource identifier (the `id_param` value) must be listed.

## 5. Gateway changes
New step between request validation and policy loading for delegated agents:
1. `bootstrap`: delegation unverified (the evaluator reports `delegation_required`).
2. `delegated` or `task`: load the delegation (and task) from the principal's IDs, organization-scoped. Verified only if it is active, unexpired, for this agent and service. `operation_allowed` = operation in delegation (and task) operations and resource constraints allow the path's resource identifier.
3. Task applicability: `REQUIRED` if the endpoint control says `requires_task`, or the credential is a task credential. `verified` = task credential and task active and unexpired. `within_scope` = task operations and constraints allow it.
4. Entitlements: fetched only if delegation is verified. The boundary is satisfied when the subject matches, the status is active and the operation is listed. Unverified delegation: entitlement boundary unsatisfied (cannot be established).
5. After context retrieval: delegated requests whose resource owner differs from the subject are denied `resource_not_owned` (external `no_matching_allow`).
6. ALLOW or REVIEW on a budget-consuming operation: compute the amount from the validated body field and check eligibility (read). Ineligible: deny with `budget_exceeded`, `amount_limit_exceeded` or `task_operations_exhausted`. REVIEW: 403 after the check.
7. ALLOW: reservation transaction (section 6), then dispatch with `X-Warden-Customer-Id` for verified delegated requests, then settlement.

## 6. Reservation transaction
```
BEGIN
  SELECT delegation FOR UPDATE            -- order: delegation, then task
  SELECT task FOR UPDATE                  -- if any
  SELECT credential, agent                -- revoked? expired? inactive?
  existing = SELECT reservation WHERE idempotency_scope = :scope
     same request_hash -> raise duplicate_request ; else -> raise idempotency_key_conflict
  check status/expiry/limits; UPDATE counters
  INSERT reservation (reserved); UPDATE api_requests (decision, dispatching, reservation_id)
  audit gateway.decision, budget.reserved
COMMIT
```
The row locks serialize concurrent requests on one delegation, so the second duplicate always sees the first reservation. The unique index on `idempotency_scope` is the backstop. Settlement uses a second transaction that locks the same rows in the same order.

## 7. MerchantHub
- `customers` gains `password_hash`, `status` (default `active`), `refunds_enabled` (default `true`).
- `security.py`: scrypt (n=2^14, r=8, p=1, 32-byte salt) with a dummy hash for unknown users.
- `identity.py`: Ed25519 signing, claims as section 2.
- Routes: `POST /internal/identity/assertions`, `GET /internal/context/customers/{id}/entitlements`.
- Business checks: delegated requests for suspended customers 403 `not_entitled`; delegated refunds require `refunds_enabled`.

## 8. Test harness
`tests/integration/hub_harness.py` adds `/hub` (mounted) to `sys.path`, provisions nothing (the `merchanthub_e2e` database exists through provisioning), resets the schema with the MerchantHub runtime role, seeds, and serves MerchantHub with Uvicorn on a random local port. Warden's test application gets settings with `MERCHANTHUB_BASE_URL` pointing at that port. `demo/agents/delegated_demo.py` is run against an in-process Warden and MerchantHub started by `tests/e2e_stack.py`.

## 9. Risks and decisions
| Item | Handling |
|---|---|
| Customer password passes through Warden | not stored or logged, only forwarded over the private network to MerchantHub |
| Consent phishing by a malicious agent | the customer sees the exact agent and scope; MerchantHub entitlements cap what can be approved |
| Consent substitution | session bound to the consent ID, approval requires the displayed `scope_hash` |
| Assertion replay | `jti` uniqueness, 120 s maximum lifetime, consent binding |
| Code interception | minted only to the authenticated initiating credential, 60 s, single use, hash only |
| Over-spending under concurrency | row locks in fixed order and checked counters |
| Unknown outcomes | reservation retained, no automatic retry |
| Delegation as a grant | it is a boundary only; policies still decide |
