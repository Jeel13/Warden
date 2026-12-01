# Architecture

Warden is a FastAPI modular monolith with a control plane and a data plane. It runs next to a separate fictional upstream (MerchantHub) and PostgreSQL. This document describes the system as implemented after Specification 09.

## Components and trust boundaries
```mermaid
flowchart TB
  subgraph Untrusted["Untrusted: internet-side clients"]
    AG[Agents<br/>scripted or LLM]
    BR[Browsers<br/>administrator, customer]
    LLM[LLM provider<br/>optional, untrusted output]
  end
  subgraph Host["Loopback-published"]
    WEB["frontend: nginx (production) or Vite (development)<br/>static app + /api, /health proxy<br/>refuses ambiguous paths, never serves /gateway"]
    BE["Warden backend :8000<br/>/gateway (data plane), /api/v1 (control plane)"]
  end
  subgraph Private["Private Compose network (no host ports)"]
    MH["MerchantHub :9000<br/>business API + /internal context and identity"]
    DB[(PostgreSQL<br/>warden, merchanthub)]
    TOOLS["on-demand tools<br/>provisioning, migrations, seeds, tests"]
  end
  AG -- "bearer agent credential" --> BE
  AG -. "prompts, tool schemas,<br/>sanitized results only" .-> LLM
  BR -- "HTTPS, HttpOnly session cookie, CSRF, Origin" --> WEB --> BE
  BE -- "service credential, constructed headers, validated path" --> MH
  BE -- "warden_app" --> DB
  MH -- "merchanthub_app" --> DB
  TOOLS -- "postgres admin (only here)" --> DB
```

**Trusted:**
- the Warden backend;
- MerchantHub's internal context, entitlement and identity endpoints, reached with the service credential;
- PostgreSQL.

**Untrusted:**
- every agent and every model output;
- browser input;
- request paths, bodies and headers;
- upstream response bodies, which are bounded, JSON-only and never trusted for authority.

## Control plane and data plane
| Plane | Routes | Responsibilities |
|---|---|---|
| Control | `/api/v1/auth`, `agents`, `services`, `policies`, `delegations`, `task-grants`, `approvals`, `dashboard`, `gateway-requests`, `audit-events`, `agent/*`, `customer/*` | administrator session, CSRF and Origin; registry, identities, credentials, policies (optimistic versions), consent, delegation, tasks, approvals, read models |
| Data | `/gateway/{service_slug}/{path}` (GET, POST, PUT, PATCH, DELETE) | authenticate, record, resolve, validate, authorize, reserve, dispatch, record outcome |

Both planes share one PostgreSQL database and the same domain modules. The policy evaluator (`app/policies/evaluator.py`) is pure: it has no HTTP, database or framework dependencies.

## Agent credential hierarchy
```mermaid
flowchart LR
  ADM[Administrator] -- issues --> IND[independent credential<br/>independent agent]
  ADM -- issues --> BOOT[bootstrap credential<br/>delegated agent:<br/>can only request delegation]
  BOOT -- "request + customer consent<br/>+ single-use code exchange" --> DEL[delegated credential<br/>bounded by delegation scope,<br/>budget and lifetime]
  DEL -- "creates (narrower only)" --> TASK[task credential<br/>operations, resources,<br/>budget, operation count,<br/>at most 1 hour]
```
- **Storage:** credentials are opaque random tokens of at least 256 bits, stored as SHA-256 hashes and shown once.
- **Checks on every request:** the credential's purpose, expiry and revocation, together with the agent, delegation and task state.
- **Revocation:** revoking a delegation revokes its tasks and every child credential.

## Customer consent and identity assertions
```mermaid
sequenceDiagram
  participant A as Shopping Assistant (bootstrap)
  participant W as Warden
  participant C as Customer browser
  participant M as MerchantHub
  A->>W: POST /api/v1/agent/delegation-requests (scope)
  W-->>A: 201 consent_url
  C->>W: POST /api/v1/customer/login (consent id, username, password)
  W->>M: POST /internal/identity/assertions (service credential)
  M-->>W: Ed25519 JWT (iss, aud, exp 60 s, jti, consent id)
  W->>W: verify (pinned EdDSA, public key only), one-time jti, consent binding
  C->>W: GET consent, then approve with the displayed scope_hash (CSRF)
  W->>M: current entitlements
  A->>W: GET request (initiating bootstrap credential) -> single-use code (60 s)
  A->>W: POST exchange(code) -> delegated credential
```
Warden stores only the external issuer and subject. The password passes through Warden once in memory and is never stored or logged.

## Gateway authorization pipeline
```mermaid
flowchart TD
  R[request] --> AU{authenticate<br/>bearer credential}
  AU -- fail --> X401[401, not recorded]
  AU --> REC[record request row]
  REC --> RP{raw path valid?<br/>registered endpoint<br/>in this organization?}
  RP -- no --> REJ[400/404/405, rejected before a decision]
  RP --> VAL{validate body, query,<br/>Idempotency-Key}
  VAL -- no --> REJ
  VAL --> AUTH[policies + agent state<br/>+ delegation/task + current entitlements<br/>+ trusted resource context + ownership]
  AUTH --> EV{pure evaluator}
  EV -- DENY --> D403[403, decision persisted,<br/>nothing sent]
  EV --> BUD{budget eligibility}
  BUD -- no --> D403
  BUD -- REVIEW --> APPR[store approval, 202,<br/>no reservation, nothing sent]
  BUD -- ALLOW --> RES[one transaction: lock delegation, task;<br/>re-check; reserve; persist dispatch intent]
  RES --> DIS[dispatch: constructed headers,<br/>service credential, no DB transaction open]
  DIS --> OUT[record outcome + settle reservation]
```
Every step that passes, fails or is skipped is recorded in the bounded authorization trace (`api_requests.trace`) at the point the pipeline reaches it. The request inspector shows it, and never shows a passed check without a recorded one.

## Approval lifecycle
```mermaid
stateDiagram-v2
  [*] --> pending: REVIEW (202)
  pending --> rejected: administrator rejects
  pending --> expired: lifetime (5 min, capped by credential, delegation, task) passed
  pending --> invalidated: revalidation fails (revoked, policy changed, denied, budget, integrity)
  pending --> executing: approve: one transaction locks approval, delegation, task; reserves
  executing --> executed: 2xx
  executing --> failed: confirmed no effect (reservation released)
  executing --> unknown: timeout or 5xx (reservation retained, never retried)
  rejected --> [*]
  expired --> [*]
  invalidated --> [*]
  executed --> [*]
  failed --> [*]
  unknown --> [*]
```
- **Binding:** the approval stores the exact validated request, the authority references, the policy snapshot and the review requirements, under a SHA-256 binding hash. Approval re-runs the same pipeline from the stored request and creates a separate execution record (`origin = 'approval_execution'`).
- **Integrity:** a concurrent approve or reject gets 409, and a tampered stored request is invalidated.

## Budget reservation and settlement
```mermaid
sequenceDiagram
  participant P as Pipeline
  participant DB as PostgreSQL
  participant M as MerchantHub
  P->>DB: BEGIN; lock delegation; lock task; re-check state, idempotency scope, counters
  P->>DB: INSERT reservation(reserved); counters += amount; request row dispatching; COMMIT
  P->>M: POST /orders/{id}/refund (Idempotency-Key derived from the scope)
  alt 2xx
    P->>DB: reservation consumed
  else confirmed no-effect status (for example 409)
    P->>DB: reservation released, counters returned
  else timeout, reset, 5xx, invalid response
    P->>DB: reservation unknown (retained)
  end
```
- **Scope:** the idempotency scope is (organization, agent, delegation, operation, client key). Reservations made before the Specification 07 change carry a legacy task-inclusive scope. Duplicate checks also match it for every task of the same delegation that holds a reservation, so a retry through any task is recognized.
- **Locking:** settlement locks the delegation, then the task, then the reservation, and settles at most once.

## Unknown execution outcomes
A request whose sending began but whose outcome was not confirmed is recorded as `unknown`, or stays `dispatching` if the outcome itself could not be recorded. Its reservation is retained, and Warden never retries it automatically: a repeat with the same key is a duplicate. The dashboard shows it in amber as *possibly executed*. Resolving it requires checking the upstream. There is no automatic reconciliation.

## PostgreSQL role isolation
| Role | Owns | Used by | Superuser |
|---|---|---|---|
| `POSTGRES_ADMIN_USER` | cluster | `db` container, on-demand `backend-tools` | yes |
| `warden_app` | `warden` (and `warden_test`) | backend, migrations, seed | no |
| `merchanthub_app` | `merchanthub` (and `merchanthub_test`, `merchanthub_e2e`) | MerchantHub | no |

`CONNECT` is revoked from `PUBLIC`, and neither runtime role can connect to the other's database.

## Production frontend serving
`frontend/Dockerfile.web` builds the app and serves `dist/` with nginx (`frontend/deploy/nginx.conf.template`).
- **Before routing:** a `map` on the raw `$request_uri` refuses dot segments, encoded dots, slashes, backslashes and NUL (400).
- **Gateway paths:** the normalized path `^/gateway` (any case) gets a fixed 404 JSON.
- **Proxy:** `/api/` and `/health/` go to the backend with the original URI.
- **App:** everything else is the app, with a deep-link fallback.
- **Headers:** CSP `default-src 'self'` (no inline script), `nosniff`, `no-referrer`, HSTS, and `Permissions-Policy`.

In `warden-demo` the backend runs with `APP_ENV=production`, which means HTTPS origins and `Secure` `__Host-` cookies.

## Frontend proxy vulnerability and fix
**Found in Specification 08 browser preparation.**
- The Vite development proxy resolves dot segments, including percent-encoded ones, before forwarding.
- Through `/api` and `/health` proxy rules dating from Specification 01, a request such as `/api/../gateway/merchanthub/products` or `/api/%2e%2e/gateway/...` reached Warden's **gateway** as a normalized path. The gateway's own raw-path validation never saw the original target.
- A temporary `/gateway` proxy rule showed the effect directly: with a valid read-only credential, `/gateway/merchanthub/orders/%2e%2e/products` was answered as `/products` (200), while the backend rejects it with 400 `invalid_path`.

**Fix:**
- **Gateway location:** the gateway stays on the backend origin.
- **Dev server:** a Vite middleware runs before the proxy. It refuses ambiguous raw targets (400) and answers `/gateway` itself (404).
- **Production server:** the production nginx server applies the same rules independently, so it doesn't rely on the dev middleware.
- **Specification 09 addition:** `%00` was added to the dev middleware after the new tests showed the dev server still forwarded `/api/v1/auth/me%00`. Warden answered it safely, but the request should never have been forwarded.

**Evidence:**
- `tests/integration/test_frontend_origin.py` sends raw bytes over a socket and asserts that Warden's `X-Request-ID` header is absent on every refused or gateway path, and present on legitimately proxied API calls.
- Against the dev server: 40 passed (the 7 production-only checks skip).
- Against the production server: 47 passed.
