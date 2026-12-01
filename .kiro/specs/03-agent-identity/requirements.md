# Requirements — Identity and credential management

## Goal
Add administrator authentication, agent identities, opaque agent credentials with expiry and revocation, authenticated registry management APIs and minimal audit persistence. Authentication establishes identity only. It does not authorize any protected business operation. Not in scope: policy evaluation, gateway forwarding, customer delegation, task grants, human approvals, audit dashboards, agent-authentication audit events.

## R1. Administrator account
1.1 One administrator account, linked to the existing demo organization, shall be created by an explicit, idempotent CLI command (`provision-admin`). Username and password come from environment variables read only by that command.
1.2 The username shall match `[a-z][a-z0-9_.-]{2,31}`. The password shall be 12 to 128 characters and not a placeholder. Invalid values shall stop the command without printing them.
1.3 Passwords shall be hashed with Argon2id through `argon2-cffi`. Plaintext passwords shall never be stored, logged, audited or returned.
1.4 Running the command again with the same password shall change nothing. With a different password it shall report the mismatch and exit non-zero without modifying the account, unless `--update-password` is given, in which case it shall replace the hash and revoke the administrator's sessions.
1.5 The administrator password shall not be provided to the `backend`, `merchant-hub` or `frontend` services. It shall be available only to an on-demand tools service.
1.6 There shall be no public registration, SSO, OAuth or password recovery.

## R2. Administrator sessions
2.1 `POST /api/v1/auth/login` shall verify the username and password and create a session. The session token shall come from `secrets` with at least 256 bits of randomness, shall have the prefix `wds_`, and shall be stored only as a SHA-256 hash.
2.2 A session shall expire eight hours after creation. Expiry and revocation shall be checked against the database on every request.
2.3 `POST /api/v1/auth/logout` shall revoke the session server-side and clear the cookie. Using the old cookie afterwards shall fail.
2.4 `GET /api/v1/auth/me` shall return the administrator (ID, username) and organization (ID, slug, name) and the CSRF token. It shall never return a password hash, session token or session hash.
2.5 Failed logins (unknown user, wrong password, disabled account) shall return the same status, code and message, and shall take comparable time.
2.6 The session cookie shall be `HttpOnly`, `SameSite=Strict`, `Path=/` and have a maximum age of eight hours. In `production` it shall be `Secure` and named with the `__Host-` prefix.
2.7 The session token shall be accepted only from the cookie. Agent credentials and session tokens shall not be interchangeable in either direction.
2.8 Disabling an administrator, or revoking a session, shall take effect on the next request.

## R3. CSRF and origin protection
3.1 Every state-changing request (`POST`, `PATCH`, `PUT`, `DELETE`) that relies on the session cookie, and the login request, shall be rejected with 403 `csrf_failed` unless its `Origin` header is present and exactly matches an entry in `ADMIN_ALLOWED_ORIGINS`.
3.2 Every authenticated state-changing request shall also carry an `X-CSRF-Token` header equal, in constant time, to the token derived from the session (`SHA-256("warden-csrf:" + session token)`). The token shall be returned by login and `me` only.
3.3 `ADMIN_ALLOWED_ORIGINS` shall be a comma-separated list of origins without wildcards. In `production` every entry shall use `https`. No CORS headers shall be added. The existing same-origin Vite proxy remains the frontend integration mechanism.
3.4 Safe methods (`GET`) shall not require the header or the origin.

## R4. Login rate limiting
4.1 Failed logins shall be limited to 5 per 15 minutes per (client address, username) pair and 20 per 15 minutes per client address. Over the limit the endpoint shall return 429 `rate_limited` with `Retry-After`, without verifying the password.
4.2 The limiter shall be in-process and bounded to 10 000 tracked keys, evicting the oldest. It shall not require Redis. Its limits and the lockout trade-off shall be documented.
4.3 Unknown usernames shall be counted like known ones.

## R5. Agent identities
5.1 `agents` shall have: UUID `id`, `organization_id`, `name` (1 to 100 characters, unique per organization), optional `description` (up to 500 characters), `agent_type` (`independent` or `delegated`), `status` (`active`, `suspended`, `revoked`, default `active`), `created_at`, `updated_at`. Agents shall not be hard-deleted.
5.2 Endpoints: `POST /api/v1/agents`, `GET /api/v1/agents`, `GET /api/v1/agents/{id}`, `POST /api/v1/agents/{id}/suspend`, `.../reactivate`, `.../revoke`.
5.3 Allowed transitions: `active → suspended`, `suspended → active`, `active → revoked`, `suspended → revoked`. Any other transition shall return 409 `invalid_transition`. Revocation is terminal and shall revoke all of the agent's credentials in the same transaction.
5.4 Transitions shall run under a row lock so concurrent transitions are serialized.
5.5 Another organization's agent shall behave exactly like a missing one (404).
5.6 The type shall be immutable after registration.

## R6. Agent credentials
6.1 A credential token shall be `wda_` followed by `secrets.token_urlsafe(32)` (256 bits). Only its SHA-256 hash (64 hex characters, unique) shall be stored.
6.2 `POST /api/v1/agents/{id}/credentials` shall issue a credential and return the plaintext token exactly once. Request fields: optional `label` (up to 64 characters) and optional `ttl_seconds`.
6.3 The lifetime shall default to 24 hours (`AGENT_CREDENTIAL_DEFAULT_TTL_SECONDS`) and shall not exceed `AGENT_CREDENTIAL_MAX_TTL_SECONDS` (default 7 days, hard upper bound 30 days). A `ttl_seconds` below 60 or above the maximum shall be rejected. Configuration with a default above the maximum shall fail startup.
6.4 An agent may have several credentials. Issuing a credential for a suspended or revoked agent shall return 409 `agent_not_active`.
6.5 `GET /api/v1/agents/{id}/credentials` shall list only safe metadata: `id`, `agent_id`, `label`, `created_at`, `expires_at`, `revoked_at`, `status` (`active`, `expired`, `revoked`). No token or hash shall ever be returned after issuance.
6.6 `POST /api/v1/agents/{id}/credentials/{credential_id}/revoke` shall revoke one credential. Revoking an already revoked credential shall return 409 `invalid_transition`.
6.7 Credentials shall belong to the same organization as their agent, enforced by a composite foreign key.

## R7. Agent authenticator
7.1 A reusable authenticator shall accept an `Authorization` header value and a database session, and return an immutable `AgentPrincipal` (`organization_id`, `agent_id`, `credential_id`, `agent_type`) or raise `AgentAuthenticationError`.
7.2 It shall accept exactly one `Bearer` token with the `wda_` prefix and a bounded length. It shall reject unknown, expired and revoked credentials, and credentials of suspended or revoked agents.
7.3 It shall read current state from the database on every call. No cache shall delay revocation, expiry or suspension.
7.4 All failures shall expose one external code (`invalid_credential`) and a reason code internally (`malformed`, `unknown`, `expired`, `revoked`, `agent_inactive`).
7.5 A delegated agent's credential shall authenticate the agent only. The principal carries no customer authority. No delegation or task tables shall be created.
7.6 A FastAPI dependency wrapping the authenticator shall exist for the future gateway. This specification mounts no application route that uses it.

## R8. Registry management API
8.1 The eight registry routes from Specification 02 shall be mounted under `/api/v1/services` with the contract in that design.
8.2 Every route shall require an authenticated administrator session. State-changing routes shall also satisfy R3.
8.3 The organization shall come only from the authenticated administrator. A client-supplied organization identifier shall be rejected as an unknown field.
8.4 Immutable fields, destination restrictions and overlap validation shall be preserved.
8.5 `PATCH /services/{id}` shall accept only `name`, `enabled`, `timeout_ms`. `PATCH .../endpoints/{endpoint_id}` shall accept only `enabled` and `risk_level`. Any attempt to change `resource_context` or `request_schema` shall return 422 and change nothing. These fields may be set in `POST .../endpoints`. Allowing later changes requires auditing and dependent-policy validation, which are not implemented.
8.6 Registry error codes shall map to stable HTTP statuses: `not_found` 404, `conflict_*` 409, `ambiguous_route`, `invalid_destination`, `invalid_auth_config`, `validation_error` 422.

## R9. Audit
9.1 `audit_events` shall have: UUID `id`, `organization_id`, `actor_type` (`admin`, `agent`, `system`, `anonymous`), nullable `actor_id`, `event_type`, nullable `target_type` and `target_id`, nullable `request_id`, `metadata` (JSONB), `created_at` (UTC). `organization_id` may be null only for `auth.login_failed`.
9.2 A reusable `AuditService` shall write events. It shall reject metadata that is not a flat mapping of short scalars, has more than 20 keys, or has a key containing `password`, `secret`, `token`, `hash`, `authorization` or `cookie`.
9.3 Events shall be recorded for: login success and failure, logout, administrator provisioning, agent registration, suspension, reactivation and revocation, credential issuance and revocation, service and endpoint creation and update (including seed creations, actor `system`).
9.4 Every administrative mutation and its audit event shall commit or roll back together. A failure to write the audit event shall roll back the mutation.
9.5 Failed-login events shall carry no submitted username or password. They may reference the administrator ID when the username matched.
9.6 The application shall provide no update or delete interface for audit events. The documentation shall not claim tamper-proof storage.
9.7 No audit query API or dashboard is included.

## R10. Database and configuration
10.1 New Alembic revisions shall create `audit_events`, `administrators`, `admin_sessions`, `agents` and `credentials` with UUID keys, `timestamptz` columns, check constraints and composite organization foreign keys. They shall upgrade from the Specification 02 head and downgrade cleanly.
10.2 Role isolation and the provisioning command shall be unchanged. The runtime role shall own the new tables.
10.3 New variables shall appear in `.env.example` as placeholders: `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `ADMIN_ALLOWED_ORIGINS`, `AGENT_CREDENTIAL_DEFAULT_TTL_SECONDS`, `AGENT_CREDENTIAL_MAX_TTL_SECONDS`. `ADMIN_PASSWORD` shall be passed only to the on-demand tools service.
10.4 The local `.env` shall be extended without printing secrets and without changing unrelated values.
10.5 New dependencies (`argon2-cffi`) shall be pinned.

## R11. Frontend
11.1 The frontend shall provide a login form, session state from `GET /api/v1/auth/me`, and a logout button. The application shell shall show the administrator and organization when signed in.
11.2 The CSRF token shall be held in memory only. No credentials shall be stored in `localStorage` or `sessionStorage`.
11.3 No agent, registry, policy or audit pages shall be built.

## R12. Tests and documentation
12.1 Tests shall use the real PostgreSQL infrastructure and cover: password verification and hashing; session expiry and logout revocation; CSRF and origin rejection; login rate limiting; unauthorized management requests on every new route; administrator and agent credential separation; organization-scoped management; agent registration, lifecycle and terminal revocation; credential issuance with one-time disclosure, hashing, expiry, revocation, multiplicity; suspension and reactivation; immediate rejection after revocation (through a test-only application using the real dependency); cross-organization rejection; registry API authorization and rejection of sensitive updates; transactional audit rollback; absence of secrets in responses, audit rows and logs; provisioning idempotency.
12.2 The route-scope guard shall list the approved routes and reject every other route.
12.3 The foundation, registry and MerchantHub regression suites shall pass. Changes to existing tests shall be limited to the route allowlist, table set and fixtures, and shall be recorded.
12.4 The README shall document provisioning, login, CSRF and origin requirements, rate-limit trade-offs and limitations. `docs/kiro-usage.md` shall record decisions, deviations and actual results.
