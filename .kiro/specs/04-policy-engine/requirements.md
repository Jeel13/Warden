# Requirements — Deterministic policy engine

## Goal
Provide a generic, deterministic authorization policy engine with identity-, operation-, resource- and parameter-level rules, three decisions (ALLOW, DENY, REVIEW), typed interfaces for future delegation and task boundaries, persisted policies, administrator management APIs and a demonstration policy set. The engine knows nothing about MerchantHub. Not in scope: gateway forwarding, customer consent, persisted delegations or task grants, human approval execution, a public evaluation endpoint, a policy editor, LLM involvement in authorization.

## R1. Architecture
1.1 The evaluator, the policy and context types, the field catalogue, the definition parser and the endpoint-metadata checker shall be pure Python modules. They shall not import FastAPI, Starlette, SQLAlchemy, HTTPX, psycopg, Pydantic, `logging`, `asyncio`, `os`, network libraries, or any other `app` package than the pure policy modules. A test shall enforce this by inspecting imports.
1.2 The evaluator shall perform no I/O, no logging and no credential authentication. Identical inputs shall produce identical decisions, including evidence order.
1.3 Persistence, request validation, management routes and audit shall live in separate modules from the pure core.
1.4 No route shall accept an authorization context from a caller.

## R2. Policy persistence
2.1 A new Alembic revision shall create `policies`: UUID `id`; `organization_id`; `service_id`; `name` (1 to 100 characters, unique per organization and service); optional `description` (up to 500); integer `version` (at least 1); `target` (JSONB); `rules` (JSONB); `enabled`; nullable `created_by` (administrator who created it, null for the system seed); `created_at`; `updated_at`.
2.2 Foreign keys shall be composite and organization-scoped: `(organization_id, service_id)` to services and `(organization_id, created_by)` to administrators.
2.3 Policies shall never be hard-deleted. No delete route shall exist.
2.4 The same revision shall add a nullable `details` JSONB column to `audit_events`. Revisions shall upgrade from `0004` and downgrade cleanly.
2.5 A loader shall return the parsed, enabled policies that target a given organization, service, agent and operation as pure policy objects. A stored policy that fails parsing shall raise an error, not be skipped.

## R3. Policy definition
3.1 `target` shall be `{"agent_ids": [...], "operation_ids": [...], "agent_type": optional}`. `agent_ids` (1 to 20 UUIDs) and `operation_ids` (1 to 20 operation IDs) shall be explicit lists. No wildcard, empty list or "all agents" form shall exist. `agent_type`, when present, shall be `independent` or `delegated`, shall only restrict, and shall never select agents by itself.
3.2 `rules` shall be a list of 1 to 20 rules. Each rule shall have `id` (unique within the policy, `[a-z][a-z0-9_-]{0,63}`), `effect` (`allow`, `deny`, `review`) and `conditions` (0 to 10 conditions). An empty list is an explicit unconditional rule. Conditions shall combine with AND, evaluated in list order with short-circuiting.
3.3 A condition shall have `field`, `op` and exactly one of `value` or `value_from`. `exists` shall use `value` (a boolean) only.
3.4 Operators: `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `exists`. `gt`, `gte`, `lt`, `lte` shall take integers only. `in` and `not_in` shall take a list of 1 to 50 scalars of one type. `eq` and `neq` shall take a string, integer or boolean. Any other operator, key or shape shall be rejected.
3.5 Literals shall be strings (up to 128 characters), integers (within ±10^12) or booleans. Floats, null, nested objects and non-list arrays shall be rejected. `value_from` shall name a trusted field (see R4.2) and shall be allowed only for `eq`, `neq`, `gt`, `gte`, `lt`, `lte`.
3.6 The definition shall reject: duplicate rule IDs, unknown keys, regular expressions, function calls, expression objects, more than the stated limits, a serialized size above 16 KiB, and field references that are not in the field catalogue.
3.7 Policy management request bodies shall be parsed with a strict JSON parser that rejects duplicate keys at any depth, non-finite numbers, bodies above 64 KiB, nesting above 12 levels and non-UTF-8 input.

## R4. Field catalogue and metadata validation
4.1 Conditions may reference only: `principal.agent_id`, `principal.agent_type`, `principal.organization_id`, `principal.delegated_user_id`, `action.operation_id`, `action.method`, `resource.type`, `resource.id`, `resource.owner_id`, `resource.attributes.<name>`, `request.path.<name>`, `request.query.<name>`, `request.body.<name>`. Names match `[a-z][a-z0-9_]{0,31}`. Nothing deeper shall be accepted.
4.2 Trusted fields are `principal.*`, `action.*` and `resource.*`. Agent-controlled fields are `request.*`. `value_from` shall reference trusted fields only.
4.3 Static types shall be checked: string fields accept only string operands and only `eq`, `neq`, `in`, `not_in`, `exists`.
4.4 When a policy is created or its target or rules change, each referenced operation's registered metadata shall be checked for every targeted operation: `request.path.<n>` names a parameter of its path template; `request.body.<n>` names a property of its `request_schema` and the operand type matches the declared type (integer, string or boolean); `resource.*` fields require a `resource_context`. Operations without a `request_schema` accept no `request.body.*` field.

## R5. Authorization context
5.1 The engine shall define immutable typed models for: principal (organization, agent, credential, agent type, optional delegated user), action (service, endpoint, operation, method), resource (type, identifier, optional trusted owner, scalar attributes), request (path, query, body), hard boundaries, delegation context and task context.
5.2 Hard boundaries shall be a set of `(kind, satisfied)` entries with kinds `organization`, `agent_scope`, `customer_entitlement`. `organization` and `agent_scope` are always required. `customer_entitlement` is required when delegation is required.
5.3 Delegation context shall state `not_applicable` or `required`, with `verified`, `user_id` and `operation_allowed`. Task context shall state `not_applicable` or `required`, with `verified`, `task_id` and `within_scope`. Neither shall have a default, so a caller cannot omit them.
5.4 Delegated agents always require delegation. Independent agents never do.
5.5 Context values shall be strictly typed: strings, integers (not booleans) and booleans only. Floats and null shall make the context invalid.

## R6. Decision semantics
6.1 The evaluator shall apply this order and stop at the first applicable step: (1) invalid context, missing required boundary, unsatisfied boundary, delegation failure or task failure gives DENY; (2) any matching `deny` rule gives DENY; (3) no matching `allow` rule gives DENY; (4) a matching `review` rule gives REVIEW; (5) otherwise ALLOW.
6.2 A policy shall be applicable only if it is enabled, in the principal's organization, in the action's service, names the agent and the operation, and satisfies any `agent_type` restriction. Disabled policies shall never grant anything.
6.3 `review` rules shall never grant access. Without a matching `allow`, a matching `review` still gives DENY.
6.4 An evaluation error (missing field in a non-`exists` condition, type mismatch, missing `value_from` referent) shall give DENY with reason `evaluation_error`.
6.5 Missing-field semantics: `exists` is true when the field is present, whatever its value, and false when absent. Every other operator shall treat an absent field as an evaluation error.
6.6 Comparisons shall be strict: operand and field value shall have exactly the same type. Booleans shall not be treated as integers. Strings shall not be coerced.
6.7 The result shall contain: decision, stable reason code, fixed safe explanation, matched rules (policy ID, version, rule ID, effect) in deterministic order, and review requirements. Policies shall be processed in a deterministic order independent of input order. The result shall contain no resource attribute values or secrets.
6.8 Reason codes: `allowed`, `review_required`, `invalid_context`, `boundary_missing`, `boundary_organization`, `boundary_agent_scope`, `boundary_customer_entitlement`, `delegation_required`, `delegation_scope`, `task_required`, `task_scope`, `explicit_deny`, `no_applicable_policy`, `no_matching_allow`, `evaluation_error`.
6.9 An ALLOW decision shall not execute anything.

## R7. Management API
7.1 Routes: `POST /api/v1/policies`, `GET /api/v1/policies`, `GET /api/v1/policies/{id}`, `PATCH /api/v1/policies/{id}`, `POST /api/v1/policies/{id}/disable`, `POST /api/v1/policies/{id}/enable`.
7.2 All routes shall require an administrator session. Mutations shall also satisfy origin and CSRF checks. The organization shall come only from the session.
7.3 Create shall take `service_id`, `name`, optional `description`, `target`, `rules`. The policy starts at version 1 and enabled. `PATCH` shall take `expected_version` and any of `name`, `description`, `target`, `rules`. `service_id` shall be immutable. `enable` and `disable` shall take `expected_version`.
7.4 Each effective modification (any change of name, description, target, rules, or enabled state) shall increment `version` by exactly one. A request that changes nothing shall return the policy unchanged, with no version change and no audit event. Enabling an enabled or disabling a disabled policy shall return 409 `invalid_transition`.
7.5 A mutation whose `expected_version` differs from the stored version shall return 409 `version_conflict` and change nothing. Concurrent mutations shall be serialized by a row lock.
7.6 A service, agent or operation that does not exist in the administrator's organization (or the service) shall return 422 `invalid_reference`, without distinguishing other organizations' records from missing ones. Invalid definitions shall return 422 `invalid_policy` with a safe location detail that never echoes input values.
7.7 Another organization's policy shall behave as missing (404).
7.8 Each mutation and its audit event shall commit or roll back together. Audit events: `policy.created`, `policy.updated`, `policy.enabled`, `policy.disabled`, actor the administrator, with the version transition in metadata and the full definition (target and rules, name, description, enabled) in `details`, so every version is reconstructable. No separate revision table shall exist.
7.9 Endpoint `resource_context` and `request_schema` updates through the registry API shall remain rejected.

## R8. Demonstration policies
8.1 The existing `seed` command shall also, idempotently, register two agents if absent (`Inventory Scout`, independent; `Shopping Assistant`, delegated) and create the demonstration policies below, using the policy service with actor `system`.
8.2 Inventory Scout shall be allowed `products.read` and `inventory.read` by one policy with an unconditional allow rule. All other operations are denied by default.
8.3 Shopping Assistant shall have: an unconditional allow for `products.read`; an allow for `orders.read` and `orders.tracking` when `resource.owner_id` equals `principal.delegated_user_id`; for `orders.refund` an allow under the same ownership condition and a review rule when `request.body.amount_cents` is greater than 5000; an unconditional deny for `orders.delete`. All Shopping Assistant policies shall also carry `agent_type: delegated`.
8.4 Policies shall target the agents' IDs. The seed shall not issue or store credentials, and shall not create delegations, task grants or customers.
8.5 Existing agents or policies that differ from the seed definition (agent type or status; policy target, rules or description) shall be reported as drift and not modified. Drift gives exit code 3.

## R9. Configuration and routes
9.1 No new environment variables or services are required.
9.2 The route-scope guard shall list the six new routes as approved and reject every other new route.
9.3 Hypothesis shall be added as a pinned development dependency.

## R10. Tests
10.1 Unit tests shall cover: default denial; explicit allow; deny precedence; review precedence over allow; review without allow; multiple policies; order independence; disabled policies; agent, operation, service and organization targeting; `agent_type` restriction not granting access; ownership comparison; threshold boundaries (at, below, above); strict types (string, bool, float); missing fields and `exists`; evaluation errors; delegated agents without verified delegation; each hard boundary; required task; invalid definitions and every limit; unsupported operators and fields; trusted-only `value_from`; duplicate JSON keys; deterministic evidence; the pure-import rule.
10.2 Property tests (Hypothesis) shall check: an unsatisfied hard boundary always gives DENY whatever the policies; a matching unconditional deny always gives DENY whatever else is present; review-only policy sets never give ALLOW or REVIEW; decisions are invariant under policy and rule reordering.
10.3 Integration tests shall use real PostgreSQL and cover: authentication and CSRF on every route; organization isolation; reference validation (agent, service, operation, cross-organization); version increments; stale-version rejection and a concurrent-update race; unchanged-update handling; audit rows with reconstructable definitions; audit-failure rollback; strict JSON; loading policies and evaluating the demonstration scenarios end to end; idempotent seeding, drift and absence of credentials, delegations or tasks.
10.4 Foundation, registry, identity and MerchantHub regression suites shall pass. Changes to existing tests shall be limited to the route allowlist and table set.
10.5 Test data shall use unique identities and supported lifecycle operations. Tests shall not delete development records.

## R11. Documentation
11.1 The README shall document the policy language, decision semantics, management API, demonstration policies and limitations.
11.2 `docs/kiro-usage.md` shall record decisions, deviations and actual results.
