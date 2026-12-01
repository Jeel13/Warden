# Design — API gateway and policy enforcement

## 0. Compatibility review
| Finding | Consequence |
|---|---|
| `resolve_for_service` returns only a `ResolvedEndpoint`, not the service's origin, timeout or organization. | Add `resolve_route` in `lookup.py` returning the endpoint and a small service snapshot. The pure resolver is unchanged. |
| The evaluator checks `customer_entitlement` before delegation. | A delegated request without verified delegation would report `boundary_customer_entitlement`. The order is changed (R7.6). The same checks run, only the reported reason for a double failure changes. |
| `Settings` has no service credential (deferred in Specification 02). | Add `merchanthub_service_credential` with the existing secret conventions. Compose already passes it through the shared runtime anchor only to `merchant-hub`, so it is added to that anchor. |
| `ApiError` has fixed messages and an optional `detail`. | Add an optional `extra` mapping of trusted fields (`reason_code`, `explanation`, `execution_status`) and new codes. |
| The request log middleware logs the decoded path without a bound. | Truncate to 200 characters. |
| Agent authentication failures have no organization. | They go to the sanitized `warden.security` logger only. |
| `JsonFormatter` whitelists log fields. | Add `event` and `reason`. |
| The `audit_events` organization is mandatory except for failed logins. | Gateway events always have an organization (the authenticated principal's). |
| `backend-tools` has no dependency on MerchantHub. | Add `depends_on: merchant-hub (healthy)` so real-upstream tests run in Compose. |
| httpx's `ASGITransport` derives `raw_path` from the client URL, and clients normalize `..`. | Unsafe-path tests drive the ASGI app with hand-built scopes, and a socket-level test sends raw bytes to a real Uvicorn. |
| The registry has no query-parameter schema and no per-operation flags. | No operation supports query parameters. No operation requires a task. Both are documented limits. |

## 1. Modules (`backend/app/gateway/`)
```
rawpath.py         pure: parse_gateway_path(raw_path, root_path) -> (slug, path)
bodyschema.py      pure: validate_body(schema, data); parse JSON via policies.strictjson
contextparse.py    pure: parse_resource_context(payload, expected_type, expected_id) -> Resource
upstream_headers.py pure: build_upstream_headers(...), derive_idempotency_key(...)
reasons.py         pure: gateway-level reasons, explanations, external reason mapping
upstream.py        UpstreamClient (httpx), UpstreamResult, UpstreamNotSent, UpstreamUnknown, UpstreamInvalid
models.py          ApiRequest (SQLAlchemy)
recorder.py        RequestRecorder: begin / reject / decision / outcome, each its own transaction, with audit
pipeline.py        GatewayPipeline: the ordered steps
router.py          the one route
```
Pure modules import only the standard library and sibling pure modules, and are added to the purity test's check where they live in `app.policies`. Gateway pure modules get their own import test.

## 2. Pipeline
```
authenticate_agent(header)                         -> 401 invalid_credential (security log)
recorder.begin()          [commit]                 -> 503 on failure
parse_gateway_path(raw_path, root_path)            -> 400 invalid_path
resolve_route(org, slug, method, path)             -> 404 not_found | 405 | 400
validate_request(query, content-type, body, schema)-> 413 | 415 | 422
load policies + agent row (one session)            -> DENY policy_unavailable on failure
build boundaries and a resource-less context
evaluate; if DENY with an early-final reason       -> persist decision, 403
if endpoint.resource_context: fetch trusted context-> DENY resource_unavailable | context_unavailable | context_invalid
build full context; evaluate
recorder.decision()       [commit, +audit]         -> 503 on failure, no dispatch
DENY -> 403 access_denied | REVIEW -> 403 approval_required
ALLOW: check origin, build request, send           (no transaction open)
recorder.outcome()        [commit, +audit]         -> 500 outcome_unrecorded on failure
return filtered upstream response
```
Early-final reasons: `invalid_context`, `boundary_*`, `delegation_*`, `task_*`, `no_applicable_policy`. They do not depend on the resource, so an early denial equals the final one. Any other early outcome (including `explicit_deny`, `no_matching_allow` and `evaluation_error`) is discarded, because a resource-less evaluation can differ from the final one (for example `exists` conditions).

Failures inside the pipeline are internal exceptions carrying the external error code, the internal reason and the identifiers known so far. One handler records the rejection through the recorder and raises `ApiError`.

## 3. Raw path
`parse_gateway_path` decodes the bytes as ASCII, requires the `/gateway/` prefix and a valid slug, then calls the existing `validate_request_path("/" + rest)`. Anything unusual (`%`, backslash, dots, empty segments) fails there. `root_path` must be empty, otherwise path arithmetic could shift. FastAPI's decoded `path` and path parameters are never read.

## 4. Request validation
- `query_string` must be empty.
- With a `request_schema`: exactly one `Content-Type` header equal to `application/json` (parameters limited to `charset=utf-8`), body read from the stream with an 8 KiB cap (413), parsed by `loads_strict` (duplicate keys, NaN, depth), validated by `validate_body`. Without one: any body byte gives 422.
- `validate_body` supports exactly the stored subset (`type: object`, `additionalProperties: false`, `required`, property types `integer`, `string`, `boolean`, with `minimum`, `maximum`, `maxLength`, `enum`). Types are compared with `type(x) is ...`. An unsupported stored schema key fails closed.
- Validated result: `ValidatedRequest(path_params, body)`. The upstream body is `json.dumps(body, sort_keys=True, separators=(",", ":"))`, so evaluation and execution share one representation.

## 5. Context and boundaries
```python
principal = Principal(org, agent, credential, agent_type, delegated_user_id=None)
action    = Action(service_id, endpoint_id, operation_id, method)
request   = RequestData(path_params, {}, body)
resource  = parse_resource_context(...)   # None when the endpoint declares none
boundaries:
  organization    = principal.org == service.org == endpoint.org == every loaded policy.org
  agent_scope     = agent row exists in org and status == active (read at decision time)
  customer_entitlement = (delegated only) HardBoundary(..., satisfied=False): no verification mechanism exists
delegation = NOT_APPLICABLE | REQUIRED(verified=False)
task       = NOT_APPLICABLE   # no operation is task-bound and no task model exists
```
The independent path supplies exactly two boundaries. The delegated path supplies three, the last unsatisfied, and a required but unverified delegation. Policies decide what an agent may do. There is no agent-type-based grant.

## 6. Trusted context
The context path is rendered by the existing `render_template` from parameters already validated by the resolver. The URL is the configured origin plus that path. The response (status 200, JSON, at most 16 KiB, strict parse) is mapped: `resource_type`, `resource_id`, `owner_id` become the resource fields, remaining non-null scalar keys become attributes. Mismatching type or identifier is `context_invalid`. The 404 case is `resource_unavailable`, shown to callers as `no_matching_allow` (external mapping in `reasons.py`), so existence is not an oracle.

## 7. Upstream client
`UpstreamClient` owns the `httpx.AsyncClient` (redirects off, `trust_env=False`, connect 2 s, pool 2 s, `Limits(max_connections=20)`), a total wall-clock bound per call (`asyncio.timeout`), streaming reads with a size cap, and exception translation:

| httpx outcome | Result |
|---|---|
| `ConnectError`, `ConnectTimeout`, `PoolTimeout` | `UpstreamNotSent` (nothing was sent) |
| `ReadTimeout`, `WriteTimeout`, `ReadError`, `WriteError`, `RemoteProtocolError`, wall-clock timeout, other transport errors | `UpstreamUnknown` |
| status 3xx, `Content-Encoding`, oversize body, non-JSON or invalid JSON body | `UpstreamInvalid(status)` (a response was received) |

Request headers are constructed, not filtered: only the allowlist exists in the call. The origin is re-validated by comparing `normalize_origin(service.upstream_base_url)` with `normalize_origin(settings.merchanthub_base_url)` before every call.

## 8. Persistence
```
api_requests(id uuid pk, organization_id fk organizations, agent_id, credential_id fk credentials,
  service_id null, endpoint_id null fk endpoints, operation_id text null, http_method text,
  decision text null check in (ALLOW, DENY, REVIEW), reason_code text null, error_code text null,
  evidence jsonb null, execution_status text not null default 'not_dispatched' check (...),
  upstream_status int null check 100..599, latency_ms int null check >= 0,
  created_at timestamptz default now(), completed_at timestamptz null,
  fk (organization_id, agent_id) -> agents(organization_id, id),
  fk (organization_id, service_id) -> services(organization_id, id),
  check (upstream_status is null or execution_status = 'confirmed_response'))
indexes (organization_id, created_at), (agent_id, created_at)
```
Revision `0006_api_requests`. `RequestRecorder` methods each open a short session and commit, writing the row update and the audit event together. Latency is measured from the start of the handler to the final update.

| State | Meaning |
|---|---|
| `not_dispatched` | no upstream business call was made (rejected, denied, or review) |
| `dispatching` | intent persisted, call about to be or being made. If it stays after a crash, the outcome is unknown |
| `confirmed_response` | the upstream responded, `upstream_status` set |
| `failed_pre_dispatch` | provably not sent (connection refused, pool timeout, origin check failed) |
| `unknown` | sending began and the result is not known (timeouts, resets) |

## 9. Responses
`access_denied` and `approval_required` add `reason_code` and `explanation` (from a fixed table) to the error object. `upstream_unavailable`, `upstream_timeout`, `upstream_invalid_response` and `outcome_unrecorded` add `execution_status`. Successful and upstream-error responses return the upstream status and body with `Content-Type: application/json`. The recorded `reason_code` is the precise internal one, the returned one is mapped.

## 10. Configuration
`MERCHANTHUB_SERVICE_CREDENTIAL` is required in Warden's `Settings` (secret rules shared with MerchantHub: not blank, not a placeholder, at least 32 characters, `SecretStr`). Compose passes it to `backend`, `backend-tools`, `admin-provision` (they load `Settings`) and `merchant-hub`. The foundation test fixtures gain the variable.

## 11. Demonstration
`demo/agents/gateway_smoke.py` uses only the standard library. It reads `ADMIN_USERNAME` and `ADMIN_PASSWORD` from the environment, signs in, issues short-lived credentials (5 minutes) for the seeded agents, calls the gateway, revokes the credentials, and prints one line per call (status and reason code). Credentials stay in memory. It never deletes anything.

## 12. Tests
Unit: raw path, body schema, context parse, header construction, reasons, upstream client against a local socket server (redirect, oversize, timeout, refused, reset, bad JSON, env proxy ignored), evaluator ordering regression, purity of gateway pure modules, security log sanitizer.

Integration (PostgreSQL, mock transport): authentication matrix, separation, resolution, ASGI raw-path attacks, validation, enforcement (ALLOW, DENY, REVIEW) with business-call counting, spoofing, context failures, corrupt policy, persistence and failure injection, unknown outcome, revocation. Real MerchantHub (Compose) for reads. Socket-level raw path test against a real server in the backend container.

## 13. Risks and decisions
| Item | Handling |
|---|---|
| Encoded or normalized paths | raw bytes, strict allowlist, ASGI and socket tests |
| Existence oracle through context 404 | external reason equal to `no_matching_allow` |
| Context fetched for agents that cannot be allowed | early-final reasons run first |
| Evaluation on a resource-less context differing from the final | only resource-independent early reasons are final |
| Timeout meaning "not executed" | timeouts are `unknown`, pre-dispatch only for connect failures |
| Outcome write failing after dispatch | row stays `dispatching`, response says unknown |
| Shared service credential | sent only to the configured origin, never logged |
| Query parameters unsupported | documented, rejects all, safest generic behavior |
| Idempotency for retried agent requests | agent-supplied key namespaced per agent, otherwise per request |
| Hub idempotency header injection on non-mutations | only mutating methods get one |
| 5xx upstream pass-through | forwarded as-is after JSON validation, status recorded |
