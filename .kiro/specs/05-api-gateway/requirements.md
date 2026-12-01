# Requirements — API gateway and policy enforcement

## Goal
Implement Warden's data plane: `/gateway/{service_slug}/{path}` authenticates an agent, validates the raw request, resolves the registered operation, retrieves trusted resource context, evaluates stored policies with the deterministic engine, persists the decision, and only then forwards the validated request to the protected upstream. Independent agents work end to end. Delegated agents stay denied until verified delegation exists (Specification 06). Not in scope: customer consent, persisted delegations or task grants, task budget reservation, approval records or execution, automatic reconciliation of unknown outcomes, gateway management or request pages in the frontend.

## R1. Route and principal
1.1 One route family shall serve `GET`, `POST`, `PUT`, `PATCH` and `DELETE` on `/gateway/{service_slug}/{path:path}`. No other method and no other gateway route shall exist.
1.2 Requests shall be authenticated only with the existing agent authenticator (`Authorization: Bearer wda_...`). Administrator session cookies, session tokens and any other credential shall not authorize a gateway request.
1.3 The organization, agent and credential shall come only from the authenticated principal. Organization, agent, customer, owner and identity values in request headers, query or body shall never be trusted or forwarded.
1.4 Warden's `/internal/...` context paths shall not be reachable through the gateway: a request is dispatched only to a registered endpoint template, and context paths are never registered by the seed.
1.5 Authentication failures shall return 401 `invalid_credential` with `WWW-Authenticate: Bearer`, indistinguishable from each other.

## R2. Pipeline
2.1 The gateway shall run these steps in order, each in a reusable function or class, stopping at the first failure: authenticate; record the authenticated request; validate the raw path; resolve the organization-scoped service and endpoint; validate the request; load policies and compute boundaries; reject requests that cannot be authorized (hard reasons) before any upstream call; retrieve trusted resource context if the endpoint declares one; build the typed context; evaluate; persist the decision; dispatch only on ALLOW; record the outcome.
2.2 The pipeline shall call the existing authenticator, resolver, policy loader and evaluator. It shall not reimplement them.
2.3 Early rejection before any upstream context call is permitted only for reasons that do not depend on the resource: `invalid_context`, `boundary_*`, `delegation_*`, `task_*`, `no_applicable_policy`.
2.4 No database transaction shall be held open across an HTTP call.
2.5 Only 2xx, 4xx and 5xx upstream responses that satisfy R9.7 shall reach the caller.

## R3. Raw path
3.1 The gateway shall validate `scope["raw_path"]` (the undecoded bytes) and shall not rely on the decoded path or on FastAPI path parameters. If `raw_path` is missing, not bytes, or `root_path` is non-empty, the request shall fail closed with 400 `invalid_path`.
3.2 The raw path shall be at most 640 bytes, ASCII, start with `/gateway/`, have a service slug matching `[a-z][a-z0-9-]{1,62}`, and an endpoint path accepted by the existing path validator (no `%`, `\`, `;`, `?`, `#`, control characters, empty segments, `.` or `..` segments, trailing slash, more than 8 segments, or segments over 64 characters).
3.3 The upstream path shall be rendered from the registered template and the extracted, validated parameters. No part of the request path shall be copied into it.
3.4 Tests shall exercise unsafe paths at the ASGI level with hand-built scopes (because HTTP clients normalize paths) and through a real server socket.

## R4. Resolution
4.1 Service lookup shall be scoped to the principal's organization. Unknown services, disabled services, unknown paths and disabled endpoints shall return the same 404 `not_found`. An unsupported method on a known path shall return 405 `method_not_allowed`.
4.2 The precise internal reason (`service_not_found`, `service_disabled`, `operation_not_found`, `endpoint_disabled`, `method_not_allowed`) shall be recorded.

## R5. Request validation
5.1 No operation supports query parameters. Any non-empty query string shall be rejected with 422 `invalid_query`.
5.2 For an operation with a `request_schema`: the body shall be required, `Content-Type` shall be exactly one `application/json` header (optionally `; charset=utf-8`), the body shall be at most 8 KiB, and it shall be parsed with the strict JSON parser (duplicate keys at any depth, non-finite numbers, non-UTF-8 and excessive nesting rejected). It shall then be validated against the registered schema subset with exact types (a boolean is not an integer, a float or numeric string is not an integer), `additionalProperties: false`, `required`, `minimum`, `maximum`, `maxLength` and `enum`, with integers limited to ±10^12.
5.3 For an operation without a `request_schema`, any request body shall be rejected with 422 `invalid_request`.
5.4 Errors: 413 `payload_too_large`, 415 `unsupported_media_type`, 422 `invalid_request`. Messages shall not echo input.
5.5 One validated request representation (path parameters, empty query, body dictionary) shall be used for policy evaluation and, serialized canonically, for the upstream body. No unvalidated field shall be forwarded.
5.6 A client `Idempotency-Key` header, if present on a mutating request, shall match `[A-Za-z0-9_-]{16,64}` (exactly one header) or the request is rejected with 422 `invalid_request`.

## R6. Trusted resource context
6.1 For an endpoint with a `resource_context`, the gateway shall render its `context_path` from the validated path parameters and fetch it from the configured upstream origin with the service credential, through the same restricted client, with redirects disabled.
6.2 The response shall be a JSON object of at most 16 KiB, parsed strictly. `resource_type` shall equal the registered `resource_type`. `resource_id` shall equal the requested identifier (`id_param` value). `owner_id`, if not null, shall be a non-empty string. All other keys with non-null values shall be scalar attributes (string, integer or boolean; names `[a-z][a-z0-9_]{0,31}`; at most 20) and null values shall be treated as absent. Floats, arrays and objects shall make the context invalid.
6.3 A 404 shall be treated as `resource_unavailable`. Any other failure to obtain valid context (transport error, timeout, non-200, malformed body, mismatched identity) shall produce a DENY decision with reason `context_unavailable` or `context_invalid`. The request shall never proceed without required context.
6.4 The reasons `resource_unavailable` and `no_matching_allow` shall appear identical to the caller (same external reason code), so a missing resource and an unauthorized one cannot be distinguished. The precise internal reason shall be recorded.
6.5 Ownership and attributes shall come only from the upstream context. The gateway shall contain no MerchantHub-specific authorization logic.

## R7. Authorization context
7.1 The gateway shall build `AuthorizationContext` from the typed models of Specification 04.
7.2 Boundary `organization` shall be satisfied only if the principal's, service's, endpoint's and every loaded policy's organization are equal. Boundary `agent_scope` shall be satisfied only if the agent row, read from the database at decision time, belongs to the organization and is active. Neither shall be a constant.
7.3 For independent agents, delegation and task contexts shall be `not_applicable` and no `customer_entitlement` boundary shall be supplied.
7.4 For delegated agents, delegation shall be `required` and unverified, and `customer_entitlement` shall be supplied as unsatisfied. No customer identity shall be fabricated. Such requests shall be denied with `delegation_required` before any upstream call.
7.5 Tasks shall be `not_applicable` for every operation in this specification, as no task model exists yet.
7.6 The evaluator shall check delegation before the customer-entitlement boundary, so a delegated request without verified delegation reports `delegation_required`. Existing semantics are otherwise unchanged. Regression tests shall cover the new order.
7.7 Authority shall come from stored policies for the agent and operation, never from the agent type alone.

## R8. Decision enforcement
8.1 ALLOW shall persist the decision and dispatch intent in one transaction before any upstream call, forward the validated request, and record the outcome.
8.2 DENY shall return 403 `access_denied` with the (external) `reason_code` and fixed `explanation`, record the decision and safe evidence, and never dispatch.
8.3 REVIEW shall return 403 `approval_required` with reason `review_required`, record the decision, and never dispatch. No approval record shall be created and 202 shall not be returned.
8.4 A corrupt stored policy, an evaluation error, a policy-loading failure or any other unavailable authorization dependency shall deny and shall not dispatch. Stored policy failures shall use reason `policy_unavailable`.
8.5 If persisting the decision fails, the gateway shall not dispatch and shall return 503 `dependency_unavailable`.
8.6 Responses to the agent shall not include matched policy or rule identifiers.

## R9. Upstream client
9.1 One shared `httpx.AsyncClient` shall be created per application with `follow_redirects=False`, `trust_env=False`, bounded connect, read, write and pool timeouts, and bounded connection limits. A transport may be injected for tests only.
9.2 The destination shall be the origin in `MERCHANTHUB_BASE_URL`. The service's stored origin shall equal it immediately before every dispatch and every context call, otherwise the request fails before any network call (`destination_not_allowed`). Request data shall never influence scheme, host or port.
9.3 Outgoing headers shall be built from an allowlist: `Authorization: Bearer <service credential>`, `Accept: application/json`, `Accept-Encoding: identity`, `Content-Type: application/json` (only with a body), `X-Warden-Agent-Id`, `X-Warden-Organization-Id`, `X-Warden-Request-Id`, and for mutating methods an `Idempotency-Key`. No other incoming header (including `Authorization`, cookies, hop-by-hop headers and any `X-Warden-*`) shall be forwarded. No customer identity header shall be sent for independent agents.
9.4 The upstream idempotency key shall be stable: derived from the agent-supplied key if present (namespaced by organization and agent), otherwise from the server request ID. The gateway shall never retry a request automatically.
9.5 The returned headers shall be limited to `Content-Type` and the server `X-Request-ID`.
9.6 Responses shall be limited to 64 KiB (and context responses to 16 KiB) while streaming. A `Content-Encoding` other than identity shall be rejected.
9.7 A final response shall have status 200 to 599 excluding 3xx. 3xx statuses and responses with a non-JSON body (except an empty body for 204 and 205) or an invalid JSON body shall be rejected as `upstream_invalid_response` (502).
9.8 `MERCHANTHUB_SERVICE_CREDENTIAL` shall become a required Warden setting validated like other secrets (not blank, not a placeholder, at least 32 characters). It shall never be logged, audited, returned or forwarded to anyone but the configured origin.
9.9 Error mapping: connection failure or pool timeout before the request was sent gives `failed_pre_dispatch` and 502 `upstream_unavailable`. A read or write timeout, a connection reset or any failure after sending began gives `unknown` and 504 `upstream_timeout`, without claiming the operation did not run.

## R10. Request persistence
10.1 A migration shall create `api_requests` with: `id` (server request ID, UUID), `organization_id`, `agent_id`, `credential_id`, nullable `service_id`, `endpoint_id` and `operation_id`, `http_method`, nullable `decision` (ALLOW, DENY, REVIEW), `reason_code`, `error_code`, `evidence` (JSONB list of `{policy_id, policy_version, rule_id, effect}`), `execution_status`, nullable `upstream_status`, `latency_ms`, `created_at`, nullable `completed_at`. Composite foreign keys shall tie agent, service to the organization.
10.2 `execution_status` shall be one of `not_dispatched`, `dispatching`, `confirmed_response`, `failed_pre_dispatch`, `unknown`. `upstream_status` shall be set only with `confirmed_response`.
10.3 A row shall be inserted and committed immediately after authentication succeeds, before any other step. If that fails the request shall not proceed (503).
10.4 The decision, evidence and dispatch intent (`dispatching` for ALLOW) shall be committed together with the `gateway.decision` audit event before dispatch.
10.5 After dispatch the outcome shall be recorded in its own transaction with its audit event. If that fails, the row remains `dispatching`, the failure shall be logged, and the response shall be 500 `outcome_unrecorded` reporting `execution_status: unknown`. It shall not claim the operation did not execute.
10.6 A timeout shall be recorded as `unknown`, never as `failed_pre_dispatch`.
10.7 No reconciliation job and no budget reservation shall be created.

## R11. Audit and logging
11.1 Audit events (actor `agent`, organization from the principal): `gateway.request_rejected`, `gateway.decision`, `gateway.executed`, `gateway.execution_failed`, `gateway.execution_unknown`. Metadata is flat and bounded. Evidence goes in `details`.
11.2 Authentication failures shall not be written to the database or attributed to an organization. They shall be logged with the server request ID and an internal reason through a bounded, sanitized security log.
11.3 Request logs shall truncate the path to 200 characters. No log, audit event or error body shall contain credentials, session cookies, the service credential or complete request bodies.
11.4 The documentation shall not claim tamper-proof auditing.

## R12. Demonstration
12.1 A scripted HTTP client shall use the seeded Inventory Scout and Shopping Assistant agents, obtain credentials through the authenticated administrator API, call the gateway, revoke the credentials, and print results without printing credentials or storing them.
12.2 Inventory Scout shall read products and inventory (200), be denied orders, order deletion and revenue reports (403), and be rejected (401) after its credential is revoked.
12.3 Shopping Assistant shall authenticate and be denied business operations with `delegation_required`.
12.4 No agent record shall be deleted. No delegation or task state shall be created.

## R13. Tests
13.1 Integration tests shall use the real PostgreSQL test database and an instrumented HTTP transport double that records every upstream call and classifies it as context or business. They shall prove DENY and REVIEW never produce a business call and that spoofed headers and credentials never reach the upstream.
13.2 Real Warden-to-MerchantHub tests shall run against the Compose `merchant-hub` service for read operations (no mutation of development data).
13.3 Tests shall cover every item of the specification's testing list: credentials (missing, malformed, expired, revoked), suspended and revoked agents, administrator separation, organization scoping, unknown and disabled services and endpoints, raw-path bypass attempts at ASGI level and through a server socket, unsupported methods, schema enforcement, duplicate JSON keys, query rejection, context validation and identity mismatch, malformed and unavailable context, corrupt policies, ALLOW, DENY and REVIEW, delegated denial, header spoofing, origin restriction, redirect rejection, timeouts and connection failures, durable persistence, decision-persistence failure, unknown outcome, outcome-persistence failure, and immediate revocation.
13.4 The route-scope guard shall list exactly the five gateway routes as new approved routes.
13.5 Earlier regression suites shall pass. Changes to existing tests shall be limited to the route allowlist, the table set, the environment fixture and the evaluator ordering regression.

## R14. Documentation
14.1 The README shall document the gateway, pipeline, request rules, upstream controls, persistence states, demonstration and limitations. `.env.example` shall describe `MERCHANTHUB_SERVICE_CREDENTIAL` as consumed by Warden and MerchantHub. `docs/kiro-usage.md` shall record decisions, deviations and actual results.
