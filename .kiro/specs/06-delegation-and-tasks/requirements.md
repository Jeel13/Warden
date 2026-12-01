# Requirements — Customer delegation and task-scoped authorization

## Goal
Let a delegated agent act for an authenticated MerchantHub customer within an explicitly consented, time-bounded and budget-bounded scope, and narrow that authority further with short-lived task grants. Budget-consuming operations reserve budget atomically before dispatch. Independent-agent behavior is unchanged. Not in scope: persistent approvals or approval execution (REVIEW stays 403 `approval_required`), automatic reconciliation, MCP, dynamic discovery, a full OAuth or OIDC server, Redis, paid services.

## R1. Identity ownership and customer authentication
1.1 MerchantHub shall own customer identities, passwords, status, entitlements, ownership and business rules. Warden shall store only the trusted issuer and external subject (`external_users`) and shall never store or log a customer password.
1.2 MerchantHub customers shall have a password hash (scrypt with a per-customer random salt), a status (`active`, `suspended`) and a `refunds_enabled` flag. Demo passwords shall come from environment variables (`MERCHANTHUB_DEMO_CUSTOMER_001_PASSWORD`, `MERCHANTHUB_DEMO_CUSTOMER_002_PASSWORD`), at least 12 characters and not placeholders. They shall not be committed or logged.
1.3 MerchantHub shall expose `POST /internal/identity/assertions` (service credential required) that verifies a username and password with constant-cost verification and returns a signed identity assertion, or one generic 401 failure.
1.4 The browser shall reach customer authentication only through narrow Warden routes (`/api/v1/customer/...`). Warden forwards the username and password to MerchantHub over the private network without storing or logging them. MerchantHub remains private.
1.5 Login shall be origin-checked and rate-limited with the existing bounded limiter (separate instance). Failures shall be generic.

## R2. Identity federation
2.1 Assertions shall be JWTs signed with Ed25519 (`EdDSA`) by a dedicated MerchantHub signing key, separate from the service credential. Warden shall hold only the public verification key. PyJWT and cryptography shall be pinned.
2.2 Warden shall verify: signature, algorithm exactly `EdDSA` (any other, including `none` and HS256, rejected), `iss` equals the configured issuer, `aud` equals the configured audience, `exp` in the future, `iat` not in the future (30 s leeway) and lifetime at most 120 s, `sub` matching `[a-z0-9_]{1,64}`, `jti` present, `purpose` and `cs` (consent-session binding) consistent with the login request. Missing claims shall fail.
2.3 Each `jti` shall be accepted at most once (unique table row). Replays shall fail.
2.4 Identity headers or customer identifiers from agents shall never be trusted.
2.5 The documentation shall not claim OAuth or OIDC compliance.

## R3. Credential purposes
3.1 `credentials` shall gain `purpose` (`independent`, `bootstrap`, `delegated`, `task`), nullable `delegation_id` and `task_grant_id`, with constraints: `delegated` requires a delegation and no task; `task` requires both; the others require neither. Composite organization-scoped foreign keys shall apply.
3.2 The migration shall set existing credentials of independent agents to `independent` and of delegated agents to `bootstrap`.
3.3 The administrator API shall issue only `independent` (independent agents) or `bootstrap` (delegated agents) credentials. Delegated and task credentials shall be issued only through code exchange and task-grant creation. Listings shall include `purpose`.
3.4 A child credential's expiry shall be at most its parent's (delegation or task) expiry. On every authentication the parent delegation and task shall be active and unexpired, otherwise the credential is rejected.
3.5 `AgentPrincipal` shall carry `purpose`, `delegation_id` and `task_grant_id`. Purpose rules: independent agents use only `independent`; delegated agents use `bootstrap`, `delegated` or `task`. Any other combination shall be rejected.
3.6 Bootstrap credentials shall never authorize gateway business operations. They may create and read delegation requests and exchange codes. Delegated credentials may create task grants and use the gateway. Task credentials may use the gateway within their task and complete their task.

## R4. Delegation requests and consent
4.1 `POST /api/v1/agent/delegation-requests` (bootstrap credential) shall create a consent session with: organization, agent, initiating credential, service, operations, resource constraints, limits, requested lifetime, status `pending`, a 15 minute expiry and an immutable `scope_hash`.
4.2 Requested operations shall be registered, enabled endpoints of the service, and each shall be targeted for the agent by an enabled policy with at least one allow rule. Lifetime shall be 60 s to 24 h. Limits (`budget_cents`, `max_amount_cents`) shall be positive integers at most 10^8 and are required when a budget-consuming operation is requested. Resource constraints map a registered resource type to 1 to 20 identifiers matching `[A-Za-z0-9_-]{1,64}`.
4.3 The response shall contain the consent session ID and a consent URL. The session ID is random (UUIDv4).
4.4 `POST /api/v1/customer/login` with a consent session ID shall start a customer session bound to that consent session and the verified subject. Without one it starts a management session. Sessions last 15 minutes, use an HttpOnly, SameSite=Strict cookie distinct from the administrator cookie, and store only token hashes.
4.5 `GET /api/v1/customer/consents/{id}` shall return the agent name and type, service, operations, constraints, limits, requested lifetime, expiry and `scope_hash`, only to a customer session bound to that consent session.
4.6 `POST .../approve` and `POST .../reject` shall require the bound customer session, the allowed origin, the customer CSRF token, the `scope_hash` the customer was shown, and a pending, unexpired session. Approval and rejection apply to the whole scope.
4.7 At approval, Warden shall fetch the customer's current entitlements and reject approval (409 `entitlement_insufficient`) unless the customer is active and entitled to every requested operation. It shall then, in one transaction, create the delegation, mark the session approved and record audit events.
4.8 The agent shall retrieve the outcome with `GET /api/v1/agent/delegation-requests/{id}` using the initiating credential. While approved and not exchanged, each retrieval mints a fresh single-use authorization code (60 s, only its hash stored, replacing any previous code) and returns it once.
4.9 `POST /api/v1/agent/delegation-requests/{id}/exchange` shall, under a row lock, require the initiating credential, a matching unexpired unused code and an approved, unexpired session, then mark the code used and issue a delegated credential, in one transaction. Replays, cross-agent or cross-credential exchanges, rejected and expired sessions shall fail with one generic error.
4.10 Agents cannot authenticate to customer routes, and customers cannot use agent routes.

## R5. Delegations
5.1 `delegations` shall store organization, agent, service, external user, operations, resource constraints, `budget_cents`, `budget_used_cents`, `max_amount_cents`, status (`active`, `revoked`, `expired` is derived), expiry, creation, revocation, revoked-by.
5.2 The delegation is an upper boundary. It shall never grant access by itself: policy evaluation still applies.
5.3 Customers (management or consent session for that subject) and administrators may revoke. Revocation shall revoke all child credentials and tasks in the same transaction. Already dispatched operations are not recalled.

## R6. Current entitlements
6.1 MerchantHub shall expose `GET /internal/context/customers/{id}/entitlements` returning `{subject, status, operations}`.
6.2 For every delegated gateway request Warden shall fetch current entitlements. The customer-entitlement boundary is satisfied only if the response is valid, the subject matches, the status is `active` and the operation is listed. Unavailable or malformed responses fail closed.
6.3 For endpoints with a resource context, a delegated request shall be denied unless the trusted owner equals the delegated subject. The denial shall look like `no_matching_allow` externally.
6.4 MerchantHub shall itself reject delegated refunds for customers who are suspended or not refund-enabled, and delegated access for suspended customers, in addition to the existing ownership checks.

## R7. Task grants
7.1 `POST /api/v1/agent/task-grants` (delegated credential) shall create a task grant and return a task credential once. The grant has operations, resource constraints, `budget_cents`, `max_amount_cents`, `max_budget_operations`, counters, status, expiry (default 15 minutes, maximum 60 minutes, never past the delegation), creation and completion timestamps.
7.2 A grant shall be rejected (422 `scope_exceeded`) if it adds an operation, drops or widens a parent resource constraint, or exceeds the parent's `max_amount_cents` or remaining budget.
7.3 `endpoint_controls` (trusted configuration, created by the seed, no API) shall mark operations as `requires_task` for delegated access and name their integer `budget_field` and `no_effect_statuses`. The seed shall configure `orders.refund` (task required, field `amount_cents`, no-effect statuses 400, 401, 403, 404, 409, 413, 415, 422).
7.4 A delegated (non-task) credential shall be denied (`task_required`) on task-required operations. A task credential shall be allowed only operations and resources within its task.
7.5 `POST /api/v1/agent/task-grants/{id}/complete` (the task credential or its parent delegated credential) shall complete a task. Completed, revoked and expired tasks shall authorize nothing.
7.6 Administrators may list, read and revoke task grants of their organization.

## R8. Budgets and reservations
8.1 Budget-consuming operations shall require exactly one `Idempotency-Key` header (16 to 64 characters `[A-Za-z0-9_-]`).
8.2 After an ALLOW decision for a budget-consuming delegated request, one transaction shall: lock the delegation row, then the task row; re-check credential, agent, delegation and task state and expiry; check the idempotency key; check `amount ≤ max_amount` for both, `delegation.used + amount ≤ budget`, `task.used + amount ≤ budget`, `task.operations_used + 1 ≤ max`; increment the counters; insert the reservation; persist the decision and dispatch intent; record audit events; commit. Any failure rolls back everything and nothing is dispatched.
8.3 Reservation idempotency scope shall be the hash of organization, agent, delegation, task, operation and client key (unique). Its request hash shall cover the operation and the canonical validated path parameters and body. Same key and same request: 409 `duplicate_request` without dispatch. Same key and a different request: 409 `idempotency_key_conflict`.
8.4 Outcomes: a 2xx response consumes the reservation; `failed_pre_dispatch` releases it; a response with a status in the operation's `no_effect_statuses` releases it; every other outcome (timeouts, resets, 5xx, invalid responses, outcome-persistence failure, crash) keeps it `unknown` or `reserved`, never released.
8.5 Release decrements the counters it incremented. Counters shall never be negative and never exceed their budgets (database checks).
8.6 DENY and REVIEW shall never reserve. For REVIEW, current budget eligibility shall be checked first: an ineligible request is denied with the budget reason instead.
8.7 Creating tasks shall never replenish the delegation's budget.
8.8 No automatic retries or reconciliation shall exist, and exactly-once execution shall not be claimed.

## R9. Gateway integration
9.1 The existing pipeline shall be extended, not duplicated. Raw-path, schema, organization, context, header, origin, precedence, durable-decision, audit and unknown-outcome behavior shall be preserved.
9.2 Boundary inputs: delegation is required for delegated agents and verified only for a delegated or task credential whose delegation is active, unexpired, for this service and agent, with a matching subject. `operation_allowed` requires the operation in the delegation (and task) scope and resource constraints satisfied. The task is required for task-required operations and for every request made with a task credential. No satisfied flag is fabricated.
9.3 Verified delegated requests shall send `X-Warden-Customer-Id` with the delegated subject. Independent and unverified requests shall never send it.
9.4 `api_requests` shall record `delegation_id` and `task_grant_id` when known. Each reservation references its `api_request_id` (unique), which avoids a circular foreign key.
9.5 Bootstrap credentials on the gateway shall be denied `delegation_required`.

## R10. APIs and separation
10.1 Agent: create and read own delegation requests, exchange codes, create, read and complete own task grants.
10.2 Customer: login, logout, session, view consent, approve, reject, list own delegations, revoke own delegation.
10.3 Administrator: list and read delegations and task grants, revoke delegations and task grants.
10.4 Records of other organizations, agents and customers shall behave as missing. Cookie-authenticated mutations shall require origin and CSRF. There shall be no hard deletion.

## R11. Persistence and audit
11.1 One Alembic revision shall add the tables and columns of this specification with organization-scoped foreign keys, state checks and non-negative counter checks, upgrade from `0006` and downgrade cleanly.
11.2 Audit events (transactional with their mutation): `delegation.requested`, `consent.approved`, `consent.rejected`, `delegation.created`, `delegation.revoked`, `credential.issued` (with purpose), `task.created`, `task.completed`, `task.revoked`, `budget.reserved`, `budget.consumed`, `budget.released`, `budget.retained`, `customer.login_succeeded`, `customer.login_failed` (organization from the consent session only when known), and gateway decisions as before.
11.3 No token, code, password, signing key, assertion or unnecessary personal data shall be logged or audited.

## R12. Configuration
12.1 New variables: `MERCHANTHUB_IDENTITY_SIGNING_KEY` (MerchantHub only), `MERCHANTHUB_IDENTITY_VERIFY_KEY` (Warden only), `IDENTITY_ISSUER`, `IDENTITY_AUDIENCE`, the two demo customer passwords (MerchantHub only), `CONSENT_URL_BASE`. Keys are base64-encoded PEM. Placeholders and malformed keys shall fail startup.
12.2 The local `.env` shall be extended without printing or committing secrets.

## R13. Frontend
13.1 `/consent/{id}` shall provide customer sign-in, the consent details and approve and reject buttons. `/customer` shall provide sign-in, own delegations and revoke. The administrator shell is unchanged. CSRF tokens stay in memory.

## R14. Tests and demonstration
14.1 Tests shall cover the specification's identity, consent, delegation, task and execution lists with real PostgreSQL. Concurrency tests shall run against real PostgreSQL.
14.2 An end-to-end test and a scripted client shall run the full Shopping Assistant scenario against a real MerchantHub instance on an isolated database (`merchanthub_e2e`), with real HTTP between Warden and MerchantHub, real customer login and consent, and real refunds. The development dataset shall not change.
14.3 Earlier regression suites shall pass. Route and table scope guards shall be updated.
14.4 README, `.env.example` and `docs/kiro-usage.md` shall document decisions, deviations and actual results.
