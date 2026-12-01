# Design — Identity and credential management

## 0. Compatibility review
| Finding in the repository | Consequence |
|---|---|
| `create_app` mounts only health routers. Errors use one envelope and `MESSAGES` lists codes. | New codes are added to `MESSAGES`. An `ApiError` exception and handler are added. |
| The request-ID middleware sets `request.state.request_id`. | Audit events read it. |
| Services use no transaction helper. The registry layer flushes and never commits. | Routes use one explicit transaction per request (`async with session.begin()`), so mutation and audit commit together. FastAPI dependency teardown timing is avoided. |
| The foundation and registry design said Specification 03 mounts the registry routers over `RegistryService`. | Routers call it unchanged and add audit events. |
| `RegistryService.update_endpoint` accepts `resource_context` and `request_schema`. | The management schema accepts only `enabled` and `risk_level`, so the layer stays reusable and the API is restricted. |
| `backend-tools` holds PostgreSQL administrator credentials. | Admin provisioning uses a separate `admin-provision` service (profile `tools`) with the runtime role only. |
| The Vite proxy forwards `/api` and keeps the `Origin` header. | Origin validation works through the proxy without CORS. |
| `audit_events` was planned for a later specification. | Only the table, the write service and event emission land here. |

## 1. Modules
```
backend/app/audit/{models.py, service.py}
backend/app/identity/
  enums.py            AgentType, AgentStatus
  models.py           Administrator, AdminSession, Agent, Credential
  passwords.py        Argon2id hashing, dummy-hash verification for timing equalization
  tokens.py           token generation, SHA-256 hashing, prefixes
  ratelimit.py        bounded in-process LoginRateLimiter
  admin_auth.py       login/logout/session lookup, CSRF token, cookie helpers, AdminPrincipal
  admin_deps.py       FastAPI dependencies: current_admin, admin_mutation
  provisioning.py     provision_admin(), used by the CLI
  agents.py           AgentService (lifecycle, credentials, audit)
  authenticator.py    AgentPrincipal, authenticate_agent(), agent_principal dependency
  schemas.py          Pydantic request/response models
  router_auth.py      /api/v1/auth/*
  router_agents.py    /api/v1/agents/*
backend/app/services/router.py   registry management routes
backend/migrations/versions/0003_audit_events.py, 0004_identity.py
```
`app/core/errors.py` gains `ApiError(status, code)` and new reason codes. `app/core/config.py` gains the new settings.

## 2. Data model
```
administrators(id uuid pk, organization_id fk organizations, username text not null unique
               check (username ~ '^[a-z][a-z0-9_.-]{2,31}$'), password_hash text not null,
               enabled bool not null default true, created_at, updated_at,
               unique (organization_id, id))
admin_sessions(id uuid pk, organization_id, administrator_id, token_hash text not null unique check (length = 64),
               created_at, expires_at not null check (expires_at > created_at), revoked_at null,
               fk (organization_id, administrator_id) -> administrators(organization_id, id))
agents(id uuid pk, organization_id fk, name text check (length between 1 and 100), description text null check (length <= 500),
       agent_type text check in ('independent','delegated'), status text check in ('active','suspended','revoked') default 'active',
       created_at, updated_at, unique (organization_id, name), unique (organization_id, id))
credentials(id uuid pk, organization_id, agent_id, token_hash text not null unique check (length = 64),
            label text null check (length <= 64), created_at, expires_at check (expires_at > created_at), revoked_at null,
            fk (organization_id, agent_id) -> agents(organization_id, id))
audit_events(id uuid pk, organization_id uuid null fk organizations,
             actor_type text check in ('admin','agent','system','anonymous'), actor_id uuid null,
             event_type text check (event_type ~ '^[a-z_]+(\.[a-z_]+)+$'), target_type text null, target_id uuid null,
             request_id uuid null, metadata jsonb not null default '{}', created_at timestamptz not null default now(),
             check (organization_id is not null or event_type = 'auth.login_failed'))
indexes: audit_events (organization_id, created_at), credentials (agent_id), admin_sessions (administrator_id)
```
Hashes are lowercase hex SHA-256 (64 characters). 0003 creates `audit_events`. 0004 creates the identity tables. Both are hand-written and downgrade by dropping tables in reverse order.

## 3. Administrator authentication

### Tokens and cookie
- Session token: `wds_` + `secrets.token_urlsafe(32)`. Stored: `sha256(token)` hex. The cookie value is the token.
- Cookie `warden_session` (development, test) or `__Host-warden_session` (production, requires `Secure`, `Path=/`, no `Domain`). Attributes: `HttpOnly`, `SameSite=Strict`, `Path=/`, `Max-Age=28800`, `Secure` in production.
- The session dependency reads the cookie only. It never reads `Authorization`.

### Session lookup (every request)
```sql
SELECT s.*, a.username, a.enabled FROM admin_sessions s JOIN administrators a
 ON a.id = s.administrator_id AND a.organization_id = s.organization_id
WHERE s.token_hash = :h AND s.revoked_at IS NULL AND s.expires_at > now() AND a.enabled
```
No row means 401 `unauthorized`. There is no cache. `AdminPrincipal(administrator_id, organization_id, session_id)` is immutable.

### CSRF
`csrf_token = sha256("warden-csrf:" + session_token).hexdigest()`. It is derived, not stored. A database read reveals only `sha256(token)`, from which the CSRF token cannot be computed. Login and `me` return it. The frontend keeps it in memory and calls `me` after a reload.

`admin_mutation` (used by every state-changing authenticated route) checks, in order: session valid (401), `Origin` present and in `ADMIN_ALLOWED_ORIGINS` (403 `csrf_failed`), `X-CSRF-Token` equal to the derived value via `hmac.compare_digest` (403 `csrf_failed`). Login checks the origin only. A missing `Origin` is rejected, so scripts must send one. Browsers send `Origin` on every cross-origin and same-origin `POST`.

### Login
1. Check origin (403).
2. Check the rate limiter for `(client_ip, username)` and `client_ip` (429 with `Retry-After`).
3. Load the administrator by lowercase username. Verify the password against the stored hash, or against a fixed dummy Argon2id hash when absent or disabled, so unknown users take comparable time.
4. Failure: record it in the limiter, persist an `auth.login_failed` audit event in its own committed transaction (administrator ID if matched, no submitted values), return 401 `invalid_credentials`.
5. Success: create the session and an `auth.login_succeeded` event in one transaction. Return `{administrator, organization, csrf_token, expires_at}` and set the cookie.

The limiter is an `OrderedDict` of key to a deque of failure times. Keys are pruned on access and the dictionary is capped at 10 000 entries. It lives on `app.state`, so tests get a fresh instance. Trade-offs: state resets on restart and is per process (one Uvicorn worker). Behind the Vite proxy every client shares one address, so the per-address limit applies to all browsers together. Keying on the pair means a remote attacker cannot lock the administrator out from another address, but a single address can still lock itself out for 15 minutes.

### Passwords
`argon2.PasswordHasher()` (Argon2id, library defaults). The dummy hash is computed once at import. Rehash on parameter change is out of scope.

### Provisioning (`python -m app.cli provision-admin [--update-password]`)
Runs in the `admin-provision` service. Reads `ADMIN_USERNAME`, `ADMIN_PASSWORD` through a small settings class that validates them and never prints values. It finds the demo organization (`merchanthub-demo`), then in one transaction: creates the administrator and an `admin.provisioned` event, or verifies the password against the stored hash (`unchanged`, or exit 3 on mismatch), or with `--update-password` replaces the hash, revokes active sessions and records `admin.password_updated`.

## 4. Agents and credentials

### AgentService
Every method takes the organization ID and an `AuditContext(actor_type, actor_id, request_id)` and writes the audit event before returning, in the caller's transaction.

| Method | Behavior |
|---|---|
| `create(data)` | name unique per organization (409 `conflict_name`) |
| `list(limit, offset)`, `get(id)` | organization-filtered, 404 otherwise |
| `suspend`, `reactivate`, `revoke` | `SELECT ... FOR UPDATE`, transition table from R5.3, 409 `invalid_transition`; `revoke` also sets `revoked_at` on every unrevoked credential |
| `issue_credential(agent_id, label, ttl)` | locks the agent, requires `active` (409 `agent_not_active`), validates the TTL against settings, creates the credential, returns `(credential, plaintext_token)` |
| `list_credentials(agent_id)` | metadata with derived status |
| `revoke_credential(agent_id, credential_id)` | 404 across organizations or agents, 409 if already revoked |

Credential `status` is derived at read time: `revoked` if `revoked_at` is set, else `expired` if `expires_at <= now()`, else `active`.

### Authenticator
```python
@dataclass(frozen=True)
class AgentPrincipal: organization_id: UUID; agent_id: UUID; credential_id: UUID; agent_type: AgentType

async def authenticate_agent(session, authorization: str | None) -> AgentPrincipal
```
Parsing: exactly `Bearer <token>`, one header, token matches `wda_[A-Za-z0-9_-]{43}`. Lookup: `credentials JOIN agents` by `token_hash`, conditions `revoked_at IS NULL AND expires_at > now() AND agents.status = 'active'`, on every call. Internally a failure carries `reason` (`malformed`, `unknown`, `expired`, `revoked`, `agent_inactive`) obtained by a second diagnostic query only on failure, never exposed externally. The dependency `agent_principal` opens its own short session, calls the function and maps failures to 401 `invalid_credential` with `WWW-Authenticate: Bearer`.

Separation: session tokens (`wds_`) and agent credentials (`wda_`) live in different tables and arrive through different channels (cookie versus `Authorization`). A session token presented as a bearer fails the prefix check. An agent token placed in the session cookie fails the prefix check and the table lookup.

## 5. Routes
All under `/api/v1`. Every response uses the standard envelope for errors.

| Route | Auth | Success |
|---|---|---|
| `POST /auth/login` | origin | 200 session info and CSRF token, sets cookie |
| `POST /auth/logout` | session + CSRF | 204, clears cookie |
| `GET /auth/me` | session | 200 |
| `POST /agents` | session + CSRF | 201 agent |
| `GET /agents?limit&offset` | session | 200 list |
| `GET /agents/{id}` | session | 200 |
| `POST /agents/{id}/suspend`, `/reactivate`, `/revoke` | session + CSRF | 200 agent |
| `POST /agents/{id}/credentials` | session + CSRF | 201 metadata plus `token` |
| `GET /agents/{id}/credentials` | session | 200 list |
| `POST /agents/{id}/credentials/{credential_id}/revoke` | session + CSRF | 200 metadata |
| `POST/GET /services`, `GET/PATCH /services/{id}`, `POST/GET /services/{id}/endpoints`, `GET/PATCH /services/{id}/endpoints/{endpoint_id}` | session (+ CSRF for POST/PATCH) | per Specification 02 |

Request models forbid unknown fields, so a body that carries `organization_id`, `status` or `agent_type` on update is rejected with 422. Path IDs are typed UUIDs, so malformed IDs return 422.

Registry audit events: `registry.service_created`, `registry.service_updated`, `registry.endpoint_created`, `registry.endpoint_updated`, with metadata limited to slug or operation ID and the names of changed fields. Agent events: `agent.registered`, `agent.suspended`, `agent.reactivated`, `agent.revoked`, `credential.issued`, `credential.revoked`. Auth events: `auth.login_succeeded`, `auth.login_failed`, `auth.logout`. Other: `admin.provisioned`, `admin.password_updated`.

Error code to status mapping is one table in `errors.py` (401 `unauthorized`, `invalid_credentials`, `invalid_credential`; 403 `csrf_failed`; 404 `not_found`; 409 `conflict_*`, `invalid_transition`, `agent_not_active`; 422 `validation_error`, `ambiguous_route`, `invalid_destination`, `invalid_auth_config`; 429 `rate_limited`).

## 6. Audit service
`AuditService.record(session, *, organization_id, actor_type, actor_id, event_type, target_type=None, target_id=None, request_id=None, metadata=None)` adds a row and flushes. It validates metadata as described in R9.2 and raises `ValueError` otherwise (a programming error, not user input). There are no update or delete methods. The table is writable by the runtime role like any other table, so the log is append-only through the application interface only, not tamper-proof. Failed-login events are the single exception to the transaction rule: they are written in their own transaction because the request fails.

## 7. Configuration and Compose
- New settings: `admin_allowed_origins` (string, parsed into a tuple), `agent_credential_default_ttl_seconds` (default 86400, at least 60), `agent_credential_max_ttl_seconds` (default 604800, at most 2 592 000). Validation fails startup for wildcards, non-origins, non-HTTPS origins in production, and default above maximum.
- `ADMIN_USERNAME` and `ADMIN_PASSWORD` are not part of `Settings`. Only the CLI provisioning settings class reads them.
- Compose: `backend` gains `ADMIN_ALLOWED_ORIGINS` and the TTL variables. `admin-provision` (profile `tools`) uses the runtime environment plus `ADMIN_USERNAME` and `ADMIN_PASSWORD`.
- The local `.env` is extended by appending missing keys (a generated administrator password and defaults). Values are never printed.
- Dependency: `argon2-cffi` added to `requirements.in` and pinned.

## 8. Frontend
- `api/auth.ts`: typed `login`, `logout`, `me` using `fetch` with `credentials: "same-origin"`, JSON bodies and the `X-CSRF-Token` header on logout.
- `hooks/useSession.ts`: state `loading | anonymous | authenticated`, holding the CSRF token in memory only.
- `pages/LoginPage.tsx`: username, password, generic error text. `StatusPage` shows the administrator and organization and a logout button. `main.tsx` chooses the page by session state.
- No localStorage or sessionStorage use. No new routes or pages.
- Verified by type check, build and an end-to-end request sequence through the Vite proxy (not a browser).

## 9. Tests (real PostgreSQL, `warden_test`)
Unit: password hashing and dummy verification, token format and entropy, limiter bounds and expiry, cookie attributes by environment, origin parsing and configuration validation, audit metadata filter, error-code mapping.

Integration (API level through `ASGITransport` with the real engine):
- `test_admin_auth`: login, generic failures, cookie and stored-hash checks, expiry, logout revocation, disabled administrator, CSRF and origin matrix, rate limit, secrets absent from responses, audit rows and logs.
- `test_agents_api`: unauthorized access on every route, registration, validation, lifecycle and terminal revocation, organization isolation, audit events.
- `test_credentials_api`: issuance and one-time token, hashing, TTL bounds, multiple credentials, revocation, expiry, suspension and reactivation, cross-organization rejection, separation from administrator sessions, immediate rejection after revocation using a test-only application with the real `agent_principal` dependency, `AgentPrincipal` contents including delegated type.
- `test_registry_api`: authorization, organization derivation, destination rules, overlap, sensitive update rejection, allowed updates, audit events.
- `test_audit_transaction`: an audit failure rolls back the mutation.
- `test_provisioning`: create, repeat, mismatch exit code, `--update-password` revoking sessions.
- Route-scope guard and migration upgrade and downgrade.

## 10. Risks and decisions
| Item | Handling |
|---|---|
| Session theft through XSS | `HttpOnly` cookie, no storage of tokens in script-accessible storage, CSRF token only in memory |
| CSRF and login CSRF | `SameSite=Strict`, mandatory `Origin` allowlist, derived CSRF header |
| Password guessing | Argon2id, rate limiting, generic failures, timing equalization |
| In-process rate limiter | documented limits, bounded memory, resets on restart |
| Agent credential disclosure | shown once, only hash stored, safe listing |
| Revocation delay | no caching, database check per request |
| Registry fields that change gateway trust | not updatable through the API until audit and dependent-policy validation exist |
| Audit not tamper-proof | stated in the README |
| Agent authentication failures are not audited | deferred to the gateway specification, where volume and context are known |
| Duplicate JSON keys in admin request bodies are not rejected | accepted for admin APIs; strict parsing is required for gateway mutations |
