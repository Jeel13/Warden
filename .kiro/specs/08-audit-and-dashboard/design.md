# Design: Audit, dashboard and product experience

## 0. Findings before implementation
| Finding | Consequence |
|---|---|
| `api_requests` has no record of which checks ran. `reason_code`, `evidence` and `execution_status` show only the outcome. | A bounded `trace` column is added. The recorder fills it at checkpoints the pipeline already passes. |
| Approval executions are separate `api_requests` rows, identified only through `approvals.execution_request_id`. | A column `origin` (`agent` or `approval_execution`) is added and backfilled, so metrics and filters never double-count. |
| The audit list needs lookups by request and target, which the existing indexes don't cover. | Two indexes are added. |
| Vite's proxy resolves `.`, `..`, `%2e` and `%2e%2e` segments. Through the proxy, `/orders/%2e%2e/products` reached `/products` and got 200. | The gateway stays on the backend origin. Vite answers `/gateway` itself with a fixed JSON 404. |
| Delegation and task reads expose only `budget_used_cents`, which mixes consumed, reserved and unknown amounts. | Read-only budget breakdown endpoints, computed from `budget_reservations`. |
| Execution controls have no API. | A read-only `execution_control` field is added to the endpoint list. |
| The frontend has no router or shared client, and is light-themed. | A small in-house router (History API), one fetch client with 401 handling, a dark component set and `lucide-react` icons. No router or UI-kit dependency. |

Revised estimate: 7 to 9 hours, against the 4 to 5 hour target. The dashboard covers nine pages, and the trace and browser harness are new. Secondary forms (service and endpoint edits) stay minimal.

## 1. Data (`0009_dashboard_trace`)
```
api_requests.trace  jsonb null  check (trace is null or jsonb_typeof(trace) = 'object')
api_requests.origin varchar not null default 'agent' check (origin in ('agent','approval_execution'))
backfill: origin = 'approval_execution' where id in (select execution_request_id from approvals)
index ix_audit_events_org_request (organization_id, request_id)
index ix_audit_events_org_target  (organization_id, target_id)
```
The downgrade drops all of these. Existing rows keep `trace = null` (historical).

## 2. Trace (`app/gateway/trace.py`, pure)
```
STAGES = authentication, organization, resolution, validation, delegation, entitlement, resource, task,
         policy, budget, approval, dispatch
STORED = passed | failed | review | pending | not_applicable | unknown
stored form: {"v": 1, "stages": {"<stage>": "<status>", ...}}   (at most 12 keys, fixed vocabulary)
```
`Trace.mark(stage, status)` records a status. `Trace.fail(reason_code)` marks the stage mapped from the reason as `failed`, or the current stage when the reason has no mapping, and removes any status recorded for later stages. `Trace.at(stage)` sets the current stage.

| Reason codes | Failed stage |
|---|---|
| `boundary_agent_scope` | authentication (agent not active) |
| `boundary_organization` | organization |
| path, resolution and controls (`service_not_found`, `endpoint_disabled`, `operation_not_found`, `method_not_allowed`, `resolution_unavailable`, `control_unavailable`, `endpoint_changed`, raw-path reasons) | resolution (by current stage) |
| `query_not_supported`, `idempotency_key*`, `body*`, `content_type`, `body_too_large`, `schema_changed`, `budget_amount` | validation |
| `delegation_required`, `delegation_scope` | delegation |
| `boundary_customer_entitlement`, `entitlement_unavailable` | entitlement |
| `context_unavailable`, `context_invalid`, `resource_unavailable`, `resource_not_owned`, `destination_not_allowed` | resource |
| `task_required`, `task_scope` | task |
| `explicit_deny`, `no_matching_allow`, `no_applicable_policy`, `invalid_context`, `evaluation_error`, `boundary_missing`, `policy_unavailable` | policy |
| `budget_*`, `amount_limit_exceeded`, `task_operations_exhausted`, `authority_changed`, `idempotency` | budget |
| `policy_changed`, `review_changed`, `approval_expired`, `already_decided`, `claim_failed` | approval |

Checkpoints. Recording only, with no change to control flow:

| Where | Records |
|---|---|
| `RequestRecorder.begin` | `authentication=passed`; for independent agents `delegation`, `entitlement` and `task` are `not_applicable`; current stage `resolution` |
| after `_resolve` | `organization=passed` (resolved within the principal's organization), `resolution=passed`; current `validation` |
| after `_validate_request` or `_revalidate_body` | `validation=passed`; current `policy` |
| `_entitlement` returns true | `entitlement=passed` |
| after context and ownership | `resource=passed`. When the endpoint has no `resource_context`: `resource=not_applicable` |
| final evaluation not DENY | `delegation=passed` (delegated agents), `task=passed` or `not_applicable` (by task applicability), `policy=passed` (ALLOW) or `review` (REVIEW) |
| before `_budget_check` | current `budget`; after it, `budget=passed`. No budget control: `budget=not_applicable` |
| ALLOW on a direct request | `approval=not_applicable` |
| `_create_approval` | `approval=pending` |
| approval execution recorder | `approval=passed`, recorded with the claim (a refused claim then fails `approval` or `budget`) |
| dispatch intent persisted | `dispatch=unknown` (possibly in flight) |
| outcome | `dispatch=passed` for 2xx; `failed` for a confirmed non-2xx or `failed_pre_dispatch`; `unknown` for an unknown outcome |

Every recorder write that updates `api_requests` (`reject`, `decision`, `_dispatch_intent`, `create_approval`, `outcome`) also writes `trace`. A DENY or reject calls `fail(reason)` first.

The display form is built by `explain(trace)` in the API:
- unrecorded stages after the first `failed`, `pending` or `review` stage are `not_reached`;
- other unrecorded stages are `unknown`;
- `trace = null` gives `{"available": false}`.

## 3. APIs
Modules:
- `app/dashboard/router.py`: summary and activity;
- `app/gateway/router_admin.py`: gateway requests;
- `app/audit/router.py`: audit events;
- additions to `app/delegation/router_admin.py`: budget breakdown;
- one field on the endpoint list.

All of them use `current_admin` and `transaction(request)`, and add `organization_id = principal.organization_id` to every query.

```
GET /api/v1/dashboard/summary?window=24h
{window, since, generated_at,
 agents:{active,suspended,revoked,total}, services:{registered,enabled}, policies:{enabled},
 requests:{total,allow,deny,review,rejected}, approval_executions:{total},
 outcomes:{unknown,unrecorded}, approvals:{pending,executing,unknown}, delegations:{active}, tasks:{active}}
GET /api/v1/dashboard/activity?window=24h
{window, bucket:"hour"|"day", buckets:[{start, allow, deny, review, rejected}]}
   generate_series over the window LEFT JOIN counts, where origin = 'agent' and created_at >= since
GET /api/v1/gateway-requests  -> [RequestSummary]
   select api_requests + agents(name,type) + services(slug,name) + credentials(purpose)
          + approvals a1 (api_request_id = r.id) + approvals a2 (execution_request_id = r.id), one statement
GET /api/v1/gateway-requests/{id} -> RequestDetail
   summary + evidence (with policy names, one query) + reservation + approval link
   + related audit events (request_id = id or target_id = id, at most 50) + explanation + dispatch + trace
GET /api/v1/audit-events -> [AuditSummary]; GET /api/v1/audit-events/{id} -> AuditDetail
   actor name by outer joins: administrators.username, agents.name, external_users.subject (customer)
GET /api/v1/delegations/{id}/budget, GET /api/v1/task-grants/{id}/budget
   {budget_cents, used_cents, consumed_cents, reserved_cents, unknown_cents, released_cents, available_cents,
    operations: {max, used} (tasks), reservations:[{id, amount_cents, status, api_request_id, created_at, settled_at}]}
```
**Validation:** filters are typed query parameters (UUIDs, an enum for decision, execution status, origin and window, a regular expression for operation and event type). Times must be timezone-aware ISO 8601, with `since < until` and a span of at most 90 days. All of these are checked by Pydantic and FastAPI, and failures map to 422 `validation_error`.

**Sanitization:** `redact()` walks the metadata and details and replaces any value whose key contains `password`, `secret`, `token`, `hash`, `authorization` or `cookie` (the existing `FORBIDDEN_KEY_PARTS`) with `"[redacted]"`. The request inspector never returns bodies, because the gateway does not store them. Approval views keep the Specification 07 fields.

**Dispatch attempted:**
- `not_dispatched` gives `no`;
- `failed_pre_dispatch` gives `not_sent`;
- `confirmed_response` gives `sent`;
- `unknown` gives `possibly`, and so does `dispatching`, whether recent or unrecorded.

## 4. Frontend
```
src/lib/router.tsx       usePath(), navigate(), <Link>, matchRoute(pattern, path); popstate; scroll reset
src/api/client.ts        api<T>(method, path, {body, csrf, query}); ApiError(status, code, reasonCode, requestId);
                         401 on an admin path -> onUnauthorized() (session expiry)
src/api/{dashboard,agents,services,policies,delegations,approvals,audit,requests}.ts
src/hooks/useResource.ts  {data, error, loading, reload} with optional pollMs (paused while the document is hidden)
src/components/ui/*      Button, Badge/StatusPill, Card, PageHeader, Table, KeyValue, Mono, EmptyState, ErrorState,
                         Loading, Dialog, ConfirmDialog, Pagination, JsonBlock, Field, Select, Toast
src/components/layout/*  Sidebar, TopBar, AppShell
src/features/<area>/*    pages and panels per area
```
- **Routes:** `/`, `/agents`, `/agents/:id`, `/services`, `/services/:id`, `/policies`, `/policies/new`, `/policies/:id`, `/delegations`, `/delegations/:id`, `/task-grants`, `/task-grants/:id`, `/approvals`, `/approvals/:id`, `/audit`, `/audit/:id`, `/requests`, `/requests/:id`. Customer routes: `/consent/:id` and `/customer`.
- **Filters:** list filters live in the URL query string, so links and refresh preserve them. Filters never contain secrets.
- **CSRF and session:** the CSRF token stays in memory, from the login or `/auth/me` response, and is passed to mutations.
- **Theme:** zinc-950 and zinc-900 surfaces, zinc-800 borders, an indigo-500 accent, emerald for allowed, rose for denied and amber for review. The font is the system UI font, with a monospace stack for technical values.
- **Charts:** a stacked-bar SVG with axis labels and a legend, using real bucket counts only.

## 5. Vite `/gateway` handling
A `configureServer` plugin middleware, registered before the proxy and the SPA fallback, answers any path starting with `/gateway` with status 404 and this body:
```
{"error":{"code":"not_found","message":"The gateway is served on the backend origin, not the frontend.","gateway_origin":"<backend origin>"}}
```
It never forwards. A test (`tests/integration/test_frontend_origin.py`) runs when `FRONTEND_URL` is set and sends raw paths over a socket. It asserts the fixed response and that no `api_requests` row was created.

## 6. Browser verification
`demo/browser/` contains its own `package.json` with `playwright-core` pinned, and `check.mjs`. The script drives the installed Google Chrome (`channel: "chrome"`) against an isolated Compose project:
```
docker compose -p warden-browser -f docker-compose.yml -f docker-compose.browser.yml up -d
  -> its own volume (warden-browser_warden-db), backend 127.0.0.1:18000, frontend 127.0.0.1:15173
```
`docker-compose.browser.yml` overrides only the published ports, `ADMIN_ALLOWED_ORIGINS` and `CONSENT_URL_BASE`. The development project and its data are separate.

## 7. Testing
- **Unit:** trace mapping and `explain`, `redact`, window and bucket computation.
- **Integration with the double:** one test per pipeline exit, plus aggregation with known fixtures (including approval executions not double-counted), filters, pagination, 422s, cross-organization access, redaction, budget breakdown with unknown amounts, and historical rows (trace null).
- **Real hub:** the delegated trace (entitlement, resource, task, budget).
- **Elsewhere:** the scope guard updates, and the frontend origin test (R14).
