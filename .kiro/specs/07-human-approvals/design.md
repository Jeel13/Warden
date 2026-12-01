# Design — Human approvals and controlled execution

## 0. Compatibility and pre-implementation findings
| Finding | Consequence |
|---|---|
| The idempotency scope included the task. A retried refund under a new task executed again (confirmed by test). | Defect fixed: scope is (organization, agent, delegation, operation, client key). Upstream idempotency keys follow. |
| Settlement read the reservation without a lock. Safe only because the outcome transaction locked the request row first. | Settlement now locks delegation, task, then the reservation, and re-reads it. |
| Polling, delivery binding and reservation revalidation behaved as specified. | Regression tests added. |
| The pipeline's `_run` mixes request parsing with authorization. | Authorization (steps after validation) is factored into `_authorize`, used by both the gateway and approval execution. |
| `decision_with_reservation` owns its transaction. | The reservation core becomes `_reserve(session, ...)`, reused by the approval claim transaction. |
| The evaluator exposes no applicable-policy list. | A pure `applicable_policy_versions(policies, ctx)` helper is added. The decision logic is unchanged. |
| `RequestRecorder.outcome` settles reservations. | It also settles the linked approval in the same transaction. |

Revised estimate: 5 to 6 hours (pipeline refactor and concurrency tests).

## 1. Data model (`0008_approvals`)
```
approvals(id, organization_id, api_request_id unique fk api_requests, agent_id, credential_id fk credentials,
  service_id, endpoint_id fk endpoints, delegation_id null, task_grant_id null, operation_id, http_method,
  request jsonb, request_hash char(64), policy_snapshot jsonb, review_requirements jsonb,
  idempotency_scope char(64) null, status, status_reason null, created_at, expires_at,
  decided_by null, decided_at null, decision_note null (<= 500), execution_request_id null unique fk api_requests,
  upstream_status null;
  fk (org, agent) agents, (org, service) services, (org, delegation) delegations, (org, task) task_grants,
  (org, decided_by) administrators;
  check status in (...); check expires_at > created_at;
  check (status in ('executing','executed','failed','unknown')) = (execution_request_id is not null) for executing and later;
  partial unique (idempotency_scope) where status in ('pending','executing','executed','unknown'))
```

## 2. Binding hash
`request_hash = sha256(canonical JSON of {organization_id, agent_id, credential_id, delegation_id, task_grant_id, service_id, endpoint_id, operation_id, method, path_params, body, idempotency_scope, policy_snapshot, review_requirements})`. It is recomputed from the stored columns before execution.

## 3. Pipeline
```
_run (gateway):    parse -> resolve -> control -> validate -> _authorize(...) -> outcome
_authorize:        policies + authority -> early deny -> entitlements -> context + ownership -> evaluate
                   -> budget eligibility (and idempotency pre-check) -> AuthorizationResult
gateway outcome:   ALLOW -> _enforce(reservation) -> _dispatch
                   REVIEW -> _create_approval -> 202
execute_approval:  lock+check approval -> load principal by credential ID -> re-resolve route -> re-validate body
                   -> _authorize(...) with the execution recorder (denials recorded on the execution request)
                   -> snapshot and requirement checks -> claim transaction -> _dispatch -> outcome settles approval
```
Approval execution uses a new `api_requests` row (`execution_request_id`), so the original REVIEW record is never rewritten, and reservations and outcomes work exactly as for direct requests.

## 4. Claim transaction (locking order: approval, delegation, task, reservation)
```
SELECT approval FOR UPDATE; require pending and not expired
[budget] _reserve(session): lock delegation, task; re-check credential, agent, delegation, task; idempotency; counters
UPDATE approval: executing, decided_by, decided_at, note, execution_request_id
UPDATE api_requests (execution): ALLOW, dispatching, evidence, references
audit approval.approved, approval.execution_claimed, gateway.decision, budget.reserved
COMMIT
```
Direct gateway reservations lock only delegation and task, so lock order is consistent.

## 5. Idempotency
| Situation | Result |
|---|---|
| REVIEW, scope has a blocking approval with the same hash | 202 with the existing approval |
| REVIEW, scope has a blocking approval with another hash | 409 `idempotency_key_conflict` |
| Any request, scope has a reservation (already executed or executing) | 409 `duplicate_request` or `idempotency_key_conflict` (Specification 06 behavior) |
| REVIEW, no client key | a new approval each time |
| Concurrent creation | partial unique index; the loser re-reads and returns the winner |

For approvals the hash used for idempotency comparison is the Specification 06 request hash (operation, path, body), so a retry with another task credential maps to the same logical request.

## 6. Agent status and administrator APIs
The agent route checks organization and agent, and for delegated approvals requires the principal's delegation to equal the approval's. Administrator routes reuse `current_admin` and `admin_mutation`. The approve route runs execution synchronously and returns the final approval.

## 7. UI
`ApprovalsPage` in the admin shell, opened from the navigation (the "Approvals" placeholder becomes active). It lists approvals with a status filter, shows details and the refund amount, and has approve and reject buttons that are disabled while a request is in flight.

## 8. Risks
| Item | Handling |
|---|---|
| Double execution | pending-to-executing transition under row lock; partial unique scope; reservation uniqueness |
| Stale authority | full re-run of the pipeline, snapshot comparison, claim-time re-checks |
| Parameter substitution | no parameters accepted, hash recomputed |
| Crash after claim | `executing` is never reclaimed |
| Approval used as a grant | the evaluator still runs; only matching review requirements are satisfied |
