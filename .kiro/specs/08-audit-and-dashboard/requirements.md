# Requirements: Audit, dashboard and product experience

## Goal
Turn the frontend into a dark, cohesive administration dashboard over the existing agent, service, policy, delegation, task, approval and audit functionality, using real backend data throughout.

The authorization feature scope is frozen. Backend additions are limited to:
- organization-scoped read APIs;
- a bounded authorization trace recorded by the existing pipeline;
- a marker that separates approval executions from agent submissions.

Not in scope: new authorization capabilities, AI policy generation, MCP, dynamic discovery, onboarding, billing, notifications, reconciliation, WebSockets, background jobs, paid services.

## R0. Pre-specification findings (recorded in `design.md`)
0.1 **Gateway through the frontend origin.** Vite's development proxy normalizes dot segments before Warden sees the path. This was verified with a valid read-only credential:
- `/gateway/merchanthub/orders/%2e%2e/products` gets 400 `invalid_path` directly, but 200 (`/products`) through the proxy;
- `./`, `%2e/` and `../` are normalized the same way.

Raw-path preservation therefore cannot be guaranteed. The gateway stays on the backend origin.

## R1. Visual design
1.1 **Theme:** dark-first, with near-black and charcoal surfaces and one restrained indigo accent. Green means allowed or succeeded, red means denied or failed, amber means review, pending or uncertain.
1.2 **Type:** monospace for identifiers, operation IDs, reason codes and technical values.
1.3 **Shared components:** one set of table, form, status pill, detail panel, empty, loading and error components, used on every page.
1.4 **Dependencies:** the only new runtime dependency is one icon library (`lucide-react`). Charts are plain SVG. No second UI framework.

## R2. Application shell
2.1 A persistent sidebar links to Overview, Agents, Services, Policies, Delegations, Task grants, Approvals, Audit logs and Requests (the request explorer and inspector). It shows the pending-approval count.
2.2 The top bar shows the administrator, the organization, backend health (live, and ready with the database) and sign-out.
2.3 **Routing:**
- Every page and detail view has a URL, and browser refresh and deep links work.
- Unknown paths show a not-found view.
- The customer consent page (`/consent/{id}`) and customer page (`/customer`) stay separate customer experiences, outside the admin shell.

2.4 **Unauthorized responses:** any administrator API answering 401 ends the in-memory session and shows the sign-in screen with a "session expired" message. After sign-in the user returns to the same URL.
2.5 **States:** loading, empty and failure states are handled consistently. Failures show the stable error code and request ID when present, and no internal details.
2.6 **No client storage:** no administrator state, CSRF token or credential is written to localStorage, sessionStorage, URLs or logs.

## R3. Dashboard and explorer APIs
Every route below needs an administrator session and is scoped to the session's organization. Lists use `limit` (1 to 100, default 50) and `offset` (at least 0). Unknown or malformed filters return 422 `validation_error`. Identifiers from another organization return 404 or empty results, never data.

3.1 `GET /api/v1/dashboard/summary?window=24h|7d|30d` returns counts, as defined in R4.
3.2 `GET /api/v1/dashboard/activity?window=24h|7d|30d` returns time buckets: hourly for 24h, daily for 7d and 30d. Each bucket counts original agent requests by outcome: ALLOW, DENY, REVIEW, or rejected before a decision. Empty buckets are returned as zeros. The query is bounded by the window.
3.3 `GET /api/v1/gateway-requests` filters by `agent_id`, `service_id`, `operation_id`, `decision` (`ALLOW|DENY|REVIEW|none`), `execution_status`, `origin` (`agent|approval_execution`), `since`, `until` (ISO 8601 with a time zone, `since < until`, span at most 90 days). Results are newest first. Agent, service, credential purpose and approval links are loaded in one query (no N+1).
3.4 `GET /api/v1/gateway-requests/{id}` returns the request inspector view (R13).
3.5 `GET /api/v1/audit-events` filters by `event_type` (exact), `category` (the prefix before the first dot), `actor_type`, `actor_id`, `target_type`, `target_id`, `request_id`, `operation_id`, `decision`, `since`, `until` (same rules). Results are newest first. Actor display names are loaded in the same query.
3.6 `GET /api/v1/audit-events/{id}` returns the event, its metadata and details.
3.7 `GET /api/v1/delegations/{id}/budget` and `GET /api/v1/task-grants/{id}/budget` return budget usage split by reservation status (R9.2), plus the most recent reservations (at most 50) with their request IDs.
3.8 **Never exposed:** credential tokens or hashes, service credentials, passwords, assertion or consent codes, raw gateway request bodies, upstream response bodies, or customer data beyond the external subject reference. Audit metadata and details are already sanitized at write time. On read, any key containing a secret-looking part is replaced with `"[redacted]"`.
3.9 **Indexes:** `audit_events (organization_id, request_id)` and `audit_events (organization_id, target_id)`, which the inspector and audit links need. No other index is added. Request and audit lists use the existing `(organization_id, created_at)` indexes.

## R4. Metric semantics (documented in the README)
4.1 **Original request:** an authenticated gateway request submitted by an agent (`api_requests.origin = 'agent'`). Approval executions (`origin = 'approval_execution'`, the row created when an administrator approves) are counted separately and never as agent submissions. Unauthenticated requests are not recorded and not counted.
4.2 **Decision counts:** `allow`, `deny` and `review` count original requests with that recorded decision within the window. `rejected` counts original requests that ended before any decision (invalid path, unknown endpoint, validation) and is shown separately from DENY. A REVIEW request that is later approved stays a REVIEW in these counts.
4.3 **Current state (not windowed):**
- `unknown_outcomes`: requests of either origin with `execution_status = 'unknown'`;
- `unrecorded_outcomes`: requests still `dispatching` more than 5 minutes after creation;
- pending approvals, which are not expired;
- active agents, registered and enabled services;
- active delegations and tasks (`status = 'active'` and not expired).

4.4 No percentages, trends or comparisons are computed beyond these counts. An empty window shows an explicit empty state.

## R5. Overview page
5.1 Shows the R4 counts, an activity chart (stacked SVG bars from 3.2), the decision distribution, the 10 most recent original requests (linked to the inspector), and pending approvals needing attention (linked).
5.2 Unknown or unrecorded outcomes are highlighted in amber with a link to the filtered request list. They are never shown as failures.
5.3 Polls every 15 seconds while visible. There are no WebSockets.

## R6. Agents page
6.1 **List:** name, type (independent or delegated), lifecycle status and creation time.
6.2 **Registration:** name, optional description and type.
6.3 **Detail:** metadata, lifecycle actions (suspend, reactivate, revoke) and the credential list with label, purpose, status and expiry.
6.4 **Credential issuance:** optional label and lifetime. The plaintext token appears only in the immediate result, with a copy action and a warning that it can't be retrieved later. It is held only in component state, and is cleared when the dialog closes or the page changes. It is never logged or placed in a URL or storage.
6.5 **Confirmation:** revoking an agent, revoking a credential and suspending require explicit confirmation. Revoking an agent is described as irreversible.

## R7. Services page
7.1 **List:** name, slug, origin, enabled status and timeout.
7.2 **Detail:** endpoints with method, path template, operation ID, risk level and enabled status.
7.3 **Read-only:** request schema, resource-context configuration and execution controls (task required, budget field, no-effect statuses).
7.4 **Updates:** only the existing supported ones. For services: name, enabled and timeout. For endpoints: enabled and risk level. Changing a resource context or request schema is not offered. Neither is service creation with a new destination.
7.5 Execution controls are read through a new read-only field on the service endpoint list: `GET /api/v1/services/{id}/endpoints` gains `execution_control` (null when absent). This is an additive change.

## R8. Policies page
8.1 **List:** name, service, enabled state, version, targeted agents and operations, and rule effects.
8.2 **Detail:** rules with effects and conditions, and a fixed explanation of the decision order: deny overrides; review needs an explicit allow and never grants or overrides a deny.
8.3 **Create and edit:** a structured JSON editor for `target` and `rules` with a documented example. Name and description are form fields. The backend validates, and its validation messages are shown.
8.4 **Concurrency:** edits and enable/disable send `expected_version`. On 409 `version_conflict` the editor keeps the user's draft, shows the current server version, and requires an explicit reload before saving again. Nothing is overwritten silently.

## R9. Delegations page
9.1 **List and detail:** agent, customer reference (the external subject), service, approved operations, resource constraints, status, expiry, per-operation limit and cumulative budget.
9.2 **Budget split:** consumed (`consumed`), reserved (`reserved`, in flight), unknown (`unknown`: retained, possibly executed) and available (`budget - used`). Unknown amounts are never counted as available or released.
9.3 **Revocation:** with confirmation. The page states that a delegation is an upper bound on authority and grants nothing by itself.

## R10. Task grants page
10.1 **List and detail:** agent, parent delegation, operations, resources, status, expiry, monetary budget and operation-count usage, with the same budget split as R9.2.
10.2 **Exhausted tasks:** when a task's operation count is exhausted, the page explains that it can't authorize further budget-consuming operations even if money remains.
10.3 **Revocation only:** revocation, with confirmation, is the only administrator action. No control expands a task's authority.

## R11. Approvals page
11.1 **List:** the pending count, a status filter and the list.
11.2 **Detail:**
- the exact operation, method and path parameters, and the body (amount and currency);
- agent, service and customer reference (through the delegation);
- review rules, expiry, the decision note and the final execution outcome;
- links to the original and execution gateway requests.

11.3 **Status wording:** each status has a distinct label and description:
- `pending`: awaiting review;
- `executing`: approved, execution in progress or its outcome unrecorded;
- `executed`;
- `rejected`;
- `expired`;
- `invalidated`, with its reason;
- `failed`: confirmed no effect;
- `unknown`: possibly executed. It is never shown as a failure or as retryable.

11.4 **Safeguards:** the backend safeguards are unchanged, and duplicate submissions are prevented.

## R12. Audit explorer
12.1 **List:** newest first and paginated, with filters for event category or type, agent, operation, decision, time range and execution outcome. The execution outcome maps to the event types `gateway.executed`, `gateway.execution_failed` and `gateway.execution_unknown`.
12.2 **Detail:** timestamps, actor, target, request ID, sanitized metadata and details (policy evidence, reason codes). It links to the related request, approval, delegation or task grant.
12.3 **Wording:** decision events and execution events are labeled differently. The page states that the audit log is append-only through the application and is not tamper-proof.

## R13. Authorization request inspector
13.1 **Shows:**
- the agent and credential purpose, and the operation, method, service and origin;
- the decision with its stable reason code and explanation;
- policy and rule evidence, with policy names;
- delegation, task and approval references;
- the reservation (amount and status);
- execution status, upstream status, latency, timestamps and related audit events;
- whether business dispatch was attempted: `no`, `not_sent` (provably not sent), `sent`, or `possibly` (unknown or unrecorded).

13.2 **Stages:** the pipeline records a bounded trace (`api_requests.trace`). Each stage gets one status, recorded only at points the pipeline actually reaches. The stages are:
- `authentication`, `organization`, `resolution`, `validation`;
- `delegation`, `entitlement`, `resource`, `task`;
- `policy`, `budget`, `approval`, `dispatch`.

The stored statuses are `passed`, `failed`, `review`, `pending`, `not_applicable` and `unknown`. A failure marks exactly one stage `failed`, chosen by the reason code (or by the stage in progress) and never by a guess.
13.3 **Display:** recorded stages show their recorded status. Unrecorded stages after a failed, pending or review stopping point are `not_reached`. Any other unrecorded stage is `unknown`. Nothing is ever shown as passed without a recorded pass.
13.4 **Historical rows:** requests recorded before the trace existed (`trace` is null) say that no trace was recorded, and show only what the columns prove.
13.5 **Engine untouched:** the trace adds no decision logic, and the evaluator is unchanged.

## R14. Gateway and the frontend origin
14.1 The gateway is served only on the backend origin. The Vite server answers every `/gateway` path, under any method, with a fixed 404 JSON response pointing to the backend origin. It never proxies to Warden and never serves the application page there.
14.2 An integration test, run against the Compose frontend, checks that gateway paths, including traversal and encoded variants, get the fixed response and create no `api_requests` rows. The README explains the architecture and the reason.

## R15. Browser verification
15.1 Real Chrome is driven through `playwright-core`, against an isolated Compose project (`warden-browser`). That project has its own PostgreSQL volume, MerchantHub and Warden on separate loopback ports. The development data is never mutated.
15.2 The run covers:
- administrator sign-in, sign-out, navigation, deep links and refresh;
- agent registration and credential issuance;
- policy edit and version conflict;
- delegation and task inspection;
- approval execution and rejection;
- audit filtering and request inspection;
- customer sign-in, consent and delegation revocation;
- loading, empty and error states;
- desktop and narrow viewports.

Screenshots are kept outside the repository, and the results are recorded.

## R16. Security and regression
16.1 **Integration tests for the new APIs:**
- missing or invalid session, and CSRF unaffected;
- cross-organization access;
- invalid filters and pagination;
- secret redaction;
- aggregation correctness, including approval execution not double-counted;
- approval linkage, and how unknown outcomes are represented;
- historical rows without a trace;
- trace contents for each pipeline exit.

16.2 **Unchanged:** the existing CSRF and Origin protections on mutations.
16.3 **Regression:** the backend, MerchantHub and unit suites pass, the frontend type check and build pass, the route and table scope guards are updated, and the dev migration and smoke test pass.
16.4 **Docs:** the README and `docs/kiro-usage.md` record decisions and actual evidence.
