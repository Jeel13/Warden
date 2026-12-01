# Design — Deterministic policy engine

## 0. Compatibility review
| Finding | Consequence |
|---|---|
| Error envelope is `{code, message, request_id}` with fixed messages and `ApiError`. | Add codes `invalid_policy`, `invalid_reference`, `version_conflict`; add an optional, additive `detail` string for safe structural locations. |
| `AuditService.record` accepts flat scalar metadata with a 200 character cap. | Policy definitions are nested and larger. Add a separate nullable `details` JSONB column and a validated `details` argument (size and depth bound, same forbidden-key rule, applied recursively). |
| `AgentService` and `RegistryService` are organization-scoped service layers using the caller's transaction. | `PolicyService` follows the same pattern. The seed reuses `AgentService`. |
| Endpoints store `resource_context`, `request_schema` and path templates. | They are the metadata source for definition checks (R4.4). |
| The admin routers use `transaction(request)`, `admin_mutation`, `current_admin`. | Policy routes reuse them unchanged. |
| The scope guard's `APPROVED_ROUTES` is data. | Six routes are added. |
| Administrator PATCH bodies are parsed by FastAPI, which keeps the last of duplicate keys. | Policy routes read the raw body and parse it with a strict parser before validation. |
| The `seed` command exits 3 on drift and prints per-section summaries. | The agent and policy sections extend the same report. |
| `agents` has no delete. | Seeded agents stay in development data. Tests use unique agents and supported lifecycle operations only. |

## 1. Module layout
```
backend/app/policies/
  # pure core: standard library and sibling pure modules only
  domain.py        enums, Condition, Rule, PolicyTarget, Policy, MatchedRule, Decision
  fields.py        field catalogue, FieldSpec, lookup in a context
  context.py       Principal, Action, Resource, RequestData, HardBoundary, DelegationContext, TaskContext, AuthorizationContext, validate_context
  definition.py    parse_target(), parse_rules(), PolicyDefinitionError(path), limits
  endpoint_check.py  OperationInfo, check_against_operations()
  evaluator.py     evaluate(policies, context) -> Decision
  strictjson.py    loads_strict(bytes) with duplicate-key rejection
  # infrastructure
  models.py        SQLAlchemy PolicyRow
  service.py       PolicyService (org-scoped create/list/get/update/enable/disable), load_policies()
  schemas.py       Pydantic request/response models
  router.py        /api/v1/policies
  demo_seed.py     demonstration agents and policies
backend/migrations/versions/0005_policies.py
```
A test parses each pure module with `ast` and fails on any import outside an allowlist (`dataclasses`, `enum`, `typing`, `collections`, `collections.abc`, `json`, `re`, `functools`, `itertools`, `math`, `__future__`, and `app.policies.<pure module>`).

## 2. Policy language
```json
{
  "target": {"agent_ids": ["<uuid>"], "operation_ids": ["orders.refund"], "agent_type": "delegated"},
  "rules": [
    {"id": "owned", "effect": "allow",
     "conditions": [{"field": "resource.owner_id", "op": "eq", "value_from": "principal.delegated_user_id"}]},
    {"id": "large", "effect": "review",
     "conditions": [{"field": "request.body.amount_cents", "op": "gt", "value": 5000}]}
  ]
}
```
Condition shapes: `{field, op, value}` or `{field, op, value_from}` (comparison operators only) or `{field, op: "exists", value: true|false}`. `in` and `not_in` take `value` as a list.

Parsing is hand-written (no Pydantic) so the core stays pure. It rejects unknown keys at every level, wrong types (checked with `type(x) is ...`, so `True` is not an integer), and reports a path such as `rules[1].conditions[0].op` with a fixed reason, never the offending value. The same parser runs when stored policies are loaded.

Limits: 20 rules, 10 conditions per rule, 50 list items, 128 character strings, ±10^12 integers, 20 agent IDs, 20 operation IDs, 16 KiB serialized definition. The strict JSON parser limits bodies to 64 KiB and nesting to 12.

### Field catalogue
| Field | Source | Static type |
|---|---|---|
| `principal.agent_id`, `.agent_type`, `.organization_id`, `.delegated_user_id` | trusted | string |
| `action.operation_id`, `action.method` | trusted | string |
| `resource.type`, `.id`, `.owner_id` | trusted | string |
| `resource.attributes.<n>` | trusted | dynamic scalar |
| `request.path.<n>` | agent-controlled | string |
| `request.query.<n>`, `request.body.<n>` | agent-controlled | dynamic scalar |

Dynamic fields are typed at definition time through endpoint metadata where possible (`request.body.*` from `request_schema`) and strictly at evaluation time otherwise.

### Endpoint-metadata check
For every targeted operation: path fields must exist in the template, body fields must exist in its `request_schema` with a matching operand type (`integer` to int, `string` to str, `boolean` to bool), and `resource.*` fields need a `resource_context`. Because a policy's rules apply to all its operations, each field must be valid for every one. Demonstration policies are therefore split by operation group.

## 3. Context and evaluator

```python
@dataclass(frozen=True) class AuthorizationContext:
    principal: Principal; action: Action; resource: Resource | None; request: RequestData
    boundaries: tuple[HardBoundary, ...]
    delegation: DelegationContext; task: TaskContext   # no defaults
```
IDs are strings. The gateway will convert UUIDs. Hard boundaries are inputs computed by trusted code (organization match, agent scope, upstream-verified customer entitlement). The evaluator does not compute them, it enforces them as upper bounds.

`validate_context` returns `None` or a reason: wrong types, empty IDs, unknown agent type or method, duplicate boundary kinds, delegation or task fields inconsistent with their applicability, floats, nulls or booleans in integer positions.

### Algorithm
```
evaluate(policies, ctx):
  1  reason = validate_context(ctx)                       -> DENY invalid_context
  2  required boundaries present?                          -> DENY boundary_missing
     any boundary unsatisfied (organization, agent_scope, customer_entitlement order) -> DENY boundary_<kind>
  3  delegation: delegated agent must have required+verified+user match+operation_allowed
               independent agent must not require it     -> DENY delegation_required | delegation_scope | invalid_context
  4  task: required must be verified and in scope         -> DENY task_required | task_scope
  5  applicable = enabled, same organization, same service, agent and operation targeted,
                  agent_type restriction satisfied; sorted by (policy id, version)
  6  evaluate every rule of every applicable policy in order (conditions left to right, short-circuit)
     any error                                            -> DENY evaluation_error
  7  any deny match                                       -> DENY explicit_deny
  8  no applicable policy                                 -> DENY no_applicable_policy
     no allow match                                       -> DENY no_matching_allow
  9  any review match                                     -> REVIEW review_required (requirements listed)
  10 otherwise                                            -> ALLOW allowed
```
All rules are evaluated even after a match (except on error), so the matched list is complete and independent of rule order. Evidence is ordered by `(policy id, rule position)`. Explanations are fixed strings per reason code, with policy and rule IDs only in structured evidence, never resource values.

Comparison helpers use exact type equality. `gt`, `gte`, `lt`, `lte` demand `type(x) is int` on both sides. `in` and `not_in` demand the field type to equal the literal element type. A missing field raises an internal error unless the operator is `exists`. A missing `value_from` referent raises the same error.

Why errors deny the whole request: a rule whose condition cannot be evaluated could have been a deny rule. Treating it as not matching would be fail-open. Authors guard conditions by ordering them (for example `action.operation_id eq ...` first) or by grouping operations per policy.

Why delegation is not a rule: it is a hard boundary. A policy cannot grant a delegated agent access without verified customer context, however it is written.

## 4. Persistence
```
policies(id uuid pk, organization_id fk organizations, service_id, name text check length 1..100,
         description text null check <= 500, version int check >= 1, target jsonb, rules jsonb,
         enabled bool default true, created_by uuid null, created_at, updated_at,
         unique (organization_id, id), unique (organization_id, service_id, name),
         fk (organization_id, service_id) -> services(organization_id, id),
         fk (organization_id, created_by) -> administrators(organization_id, id))
audit_events.details jsonb null
index policies (organization_id, service_id)
```
Revision `0005_policies`. The agent-in-policy relationship is validated in the service layer (agent IDs live inside JSON), because a foreign key cannot reference JSON members. The loader re-checks nothing about existence: the evaluator only matches IDs.

### PolicyService
- Every query filters by `organization_id`.
- `create`: parse definition, verify the service (organization-scoped), agents (organization-scoped, matching `agent_type` if given) and operations (endpoints of the service), run the metadata check, insert version 1, audit `policy.created` with `details`.
- `update`: `SELECT ... FOR UPDATE`, compare `expected_version`, apply changes, compare normalized definitions, return unchanged if identical, else validate references when target or rules changed, set `version = version + 1` and `updated_at`, audit `policy.updated`.
- `set_enabled`: same locking and version check, 409 `invalid_transition` if no change, version increment, audit `policy.enabled` or `policy.disabled`.
- `load_policies(session, organization_id, service_id, agent_id, operation_id)`: enabled policies whose `target->'agent_ids'` contains the agent, converted to pure `Policy` objects through the same parser. Operation and `agent_type` filtering stay in the evaluator, so the loader cannot silently narrow semantics.
- Normalized definition: parsed objects re-serialized in a canonical form (sorted target lists, rule order preserved), so equality and stored JSON are canonical.

### Audit
`AuditService.record(..., details=...)` validates `details` (JSON-serializable, at most 16 KiB serialized, nesting at most 8, no key containing `password`, `secret`, `token`, `hash`, `authorization`, `cookie` at any depth). Policy events store `{"name", "description", "enabled", "target", "rules"}` of the version just written, so every version is reconstructable from the event stream. Metadata keeps flat values: `policy_id`, `version_from`, `version_to`, `service_id`.

## 5. API
Routes are under `/api/v1/policies` and follow the existing patterns: `current_admin` for reads, `admin_mutation` for mutations, `transaction(request)` per request, organization from the principal.

Bodies are read with `await request.body()` (limit 64 KiB), parsed with `loads_strict`, then validated by a Pydantic model (`extra="forbid"`) whose `target` and `rules` fields are raw JSON handed to the pure parser. Pydantic errors map to 422 `validation_error`, parser errors to 422 `invalid_policy` with `detail`.

| Route | Body | Success | Errors |
|---|---|---|---|
| `POST /policies` | `service_id`, `name`, `description?`, `target`, `rules` | 201 policy | 409 `conflict_name`, 422 `invalid_policy` / `invalid_reference` / `validation_error` |
| `GET /policies?limit&offset&service_id` | none | 200 list | none |
| `GET /policies/{id}` | none | 200 policy | 404 |
| `PATCH /policies/{id}` | `expected_version`, any of `name`, `description`, `target`, `rules` | 200 policy | 404, 409 `version_conflict` / `conflict_name`, 422 |
| `POST /policies/{id}/disable` and `/enable` | `expected_version` | 200 policy | 404, 409 `version_conflict` / `invalid_transition` |

Read routes use the same envelope. `PolicyRead` includes `version`, `enabled`, `target`, `rules`, `created_by`, timestamps.

## 6. Demonstration policies
Seeded by `app/policies/demo_seed.py` after the registry seed, inside the existing transaction, through `AgentService` and `PolicyService` with actor `system`.

| Policy name | Agent | Operations | Rules |
|---|---|---|---|
| `inventory-scout-read` | Inventory Scout (independent) | `products.read`, `inventory.read` | `allow` unconditional |
| `shopping-assistant-catalog` | Shopping Assistant (delegated) | `products.read` | `allow` unconditional |
| `shopping-assistant-orders-read` | Shopping Assistant | `orders.read`, `orders.tracking` | `allow` if `resource.owner_id eq principal.delegated_user_id` |
| `shopping-assistant-refund` | Shopping Assistant | `orders.refund` | `owned-allow` as above; `large-refund-review` if `request.body.amount_cents gt 5000` |
| `shopping-assistant-delete-deny` | Shopping Assistant | `orders.delete` | `deny` unconditional |

The four Shopping Assistant policies carry `agent_type: delegated`. Operation grouping satisfies R4.4. Everything else is denied by default. Drift compares agent type and status, and each policy's description, target and rules. Enabled state is not drift (an administrator may disable a policy deliberately).

## 7. Tests
Unit (no database): `test_policy_definition`, `test_strict_json`, `test_evaluator`, `test_evaluator_properties` (Hypothesis, 200 examples each), `test_policy_purity`. Integration: `test_policy_api`, `test_policy_loader`, `test_demo_policies`, plus route-scope and table-set updates.

Property strategies draw from a small vocabulary (two owners, two amounts, boundary subsets, effects, short condition lists) so every generated policy parses and the properties are meaningful.

## 8. Risks and decisions
| Item | Handling |
|---|---|
| Fail-open from silently skipping a bad rule | evaluation errors deny the request |
| Type confusion (`True` as 1, `"5000"` as 5000) | exact type equality, no coercion, parser and evaluator both strict |
| Policy author bypassing hard restrictions | boundaries, delegation and task checks run before and independently of policy rules |
| Agent-type wildcard | `agent_type` only restricts, `agent_ids` is mandatory |
| Lost updates | `expected_version` plus row lock |
| Rules on mismatched operations | definition-time metadata check, grouped demo policies |
| Policy references that become stale | agents and endpoints cannot be deleted, and endpoint sensitive fields cannot be changed through the API |
| Registry sensitive-field updates | still rejected, so dependent-policy validation cannot be bypassed |
| Audit table not tamper-proof | stated in the README |
| `query` parameter types are unconstrained by metadata | evaluated strictly at runtime, so a type mismatch denies |
