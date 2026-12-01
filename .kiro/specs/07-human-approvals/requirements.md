# Requirements — Human approvals and controlled execution

## Goal
Replace the terminal REVIEW response with a persistent approval: the gateway stores the exact validated request, returns 202, and an administrator of the same organization approves or rejects it. Approval re-runs the existing enforcement pipeline against current state, reserves budgets atomically, executes the stored request at most once and records the outcome. Approval satisfies review requirements only. It never overrides a deny, adds permissions, bypasses resource restrictions or raises a budget. Not in scope: workers, queues, Redis, retries, reconciliation, transferable approval tokens, approval chains, notifications, MCP.

## R0. Specification 06 verification (pre-implementation)
0.1 Concurrent polling of an approved consent leaves exactly one valid code. Code delivery requires the initiating credential to be the caller and currently valid.
0.2 The idempotency scope for budget-consuming operations is (organization, agent, delegation, operation, client key), excluding the task. A retry of the same logical operation through another task is a duplicate (same request) or a conflict (different request) and is never executed again. A new logical operation uses a new key.
0.3 The reservation transaction re-checks credential, agent, delegation and task state.
0.4 Settlement locks the reservation row and settles at most once.
0.5 Regression tests cover each item.

## R1. Approval persistence
1.1 Revision `0008` creates `approvals` with: `id`, `organization_id`, `api_request_id` (original request, unique), `agent_id`, `credential_id`, `service_id`, `endpoint_id`, nullable `delegation_id` and `task_grant_id`, `operation_id`, `http_method`, `request` (canonical JSON: operation, method, path parameters, body), `request_hash` (SHA-256 over the request and its authority), `policy_snapshot` (applicable policy IDs and versions), `review_requirements`, nullable `idempotency_scope`, `status`, `created_at`, `expires_at`, nullable `decided_by`, `decided_at`, `decision_note` (at most 500 characters), `status_reason`, nullable `execution_request_id` (unique), nullable `upstream_status`.
1.2 Foreign keys are organization-scoped. Requests and execution requests reference `api_requests`.
1.3 One approval per idempotency scope may be in a blocking state (`pending`, `executing`, `executed`, `unknown`), enforced by a partial unique index.
1.4 No credential, password, code, service credential or upstream response body is stored.

## R2. Lifecycle
2.1 States: `pending`, `rejected`, `expired`, `invalidated`, `executing`, `executed`, `failed`, `unknown`. Allowed transitions: pending to rejected, expired, invalidated or executing. Executing to executed, failed or unknown. All others are terminal and not executable.
2.2 The default lifetime is 5 minutes, capped at the original credential's, delegation's and task's expiry.
2.3 Expiry is evaluated lazily on read and on decision, and persisted on a decision attempt.
2.4 Execution runs synchronously in the approval request. There is no separate approved state or queue.
2.5 An unresolved `executing` approval is treated as possibly dispatched and is never reclaimed.

## R3. Creation
3.1 When the evaluator returns REVIEW after every boundary, entitlement, resource, task and budget-eligibility check, the gateway persists the REVIEW decision, the approval and the `approval.created` audit event in one transaction, dispatches nothing, reserves nothing, and returns 202 with `request_id`, `approval_id`, `status`, `reason_code`, `expires_at` and `status_url`.
3.2 A persistence or audit failure returns 503 and creates no approval.
3.3 Denied or ineligible requests never create approvals.

## R4. Immutable binding
4.1 The approval binds organization, agent, credential, delegation, task, service, endpoint, method, path parameters, body, idempotency scope, policy snapshot and review requirements. The hash is recomputed before execution. A mismatch invalidates the approval (`integrity`).
4.2 The approve and reject routes accept only an optional `note`. Any other field is rejected with 422.
4.3 Agents receive no approval token: only an identifier that is useless without their own valid credential.

## R5. Idempotency
5.1 Budget-consuming delegated operations keep the mandatory `Idempotency-Key`. The same scope and request return the existing blocking approval (202) instead of a new one. The same scope with a different request returns 409 `idempotency_key_conflict`. If the operation already executed (a reservation exists), 409 `duplicate_request`.
5.2 Requests with an optional client key (independent agents) are scoped by organization, agent, operation and key, with the same behavior.
5.3 Requests without a client key create a new approval each time. Duplicates are then prevented only by the administrator deciding each one, and each execution still happens at most once.
5.4 Concurrent creation is safe: the partial unique index decides, and the loser returns the winner's approval.

## R6. Administrator decision
6.1 `POST /api/v1/approvals/{id}/approve` and `/reject` require an administrator session of the approval's organization, origin and CSRF. Other organizations get 404.
6.2 Decisions are serialized by a row lock. Only one claim can move an approval from pending to executing. Duplicate, concurrent or post-decision actions return 409 `invalid_transition` and never execute.
6.3 Rejection records the decider, time, note and audit event.

## R7. Revalidation
7.1 Approval execution reconstructs the request from storage and runs the existing pipeline steps against current state. It does not use the plaintext token: it loads the credential by its stored ID and requires it, the agent, delegation and task to be active and unexpired.
7.2 It re-resolves the endpoint (service and endpoint enabled, same endpoint), re-validates the body against the current schema, reloads policies, re-checks delegation scope, current entitlements, trusted resource context and ownership, task scope, and budget eligibility.
7.3 If the applicable policy snapshot (IDs and versions) differs, the approval is invalidated (`policy_changed`).
7.4 A current DENY invalidates the approval and nothing executes. A current REVIEW proceeds only if its review requirements are a subset of the stored ones. ALLOW with an unchanged snapshot proceeds.
7.5 The evaluator is not modified to know about approvals. Only a pure helper returning applicable policy versions is added.

## R8. Execution claim and budgets
8.1 One transaction locks the approval, then the delegation, then the task (compatible with Specification 06). It re-checks the approval is pending and unexpired, re-checks authority and idempotency, reserves budgets for budget-consuming operations, marks the approval `executing` with the decider and execution request, persists the execution request's decision and dispatch intent, writes audit events, and commits before any upstream call.
8.2 Any failure rolls back and nothing is dispatched.
8.3 Revocation affects subsequent claims, not already dispatched operations.

## R9. Outcomes
9.1 Outcomes are settled by the existing dispatch and settlement code. The approval becomes `executed` (2xx), `failed` (pre-dispatch failure or a no-effect status, reservation released), or `unknown` (timeouts, resets, ambiguous responses, reservation retained) in the same transaction as the outcome. Upstream non-2xx responses to non-mutating requests are `failed`.
9.2 If recording the outcome fails, the approval stays `executing` and the reservation stays `reserved`.
9.3 Nothing is retried or reconciled.

## R10. APIs
10.1 Administrator: `GET /api/v1/approvals` (pagination at most 100, `status` filter), `GET /api/v1/approvals/{id}`, `POST .../approve`, `POST .../reject`.
10.2 Agent: `GET /api/v1/agent/approvals/{id}`, only for the original agent, and for delegated approvals only with a delegated or task credential of the same delegation. Bootstrap credentials and other agents get 404. Once the delegation or the agent's credentials are revoked or expired, the agent can no longer authenticate to read it. Administrators still can.
10.3 Responses contain the stored request (validated fields only), status, reason, timestamps, decision and upstream status, never upstream bodies or customer personal data.
10.4 No hard deletion.

## R11. Administrator UI
11.1 An approvals page in the administrator shell: pending count, status filter, list, details (agent, service, operation, resource, exact parameters, refund amount and currency, review reason, created and expiry times, decision and outcome), approve and reject with an optional note, and a note that the snapshot is revalidated before execution. Buttons are disabled while a request is in flight.

## R12. Audit
12.1 Events: `approval.created`, `approval.approved`, `approval.rejected`, `approval.expired`, `approval.invalidated`, `approval.execution_claimed`, `approval.executed`, `approval.failed`, `approval.unknown`, plus the existing gateway and budget events. Mutation events are transactional. No secrets or unnecessary personal data.

## R13. Demonstration and tests
13.1 The scripted demo performs scenarios 1 to 16 of the specification against isolated MerchantHub data with real consent and tasks.
13.2 Real-PostgreSQL tests cover the specification's test list, including concurrency, failure injection and real refunds. Denied, rejected, expired and invalidated approvals never invoke business operations.
13.3 Earlier regression suites pass. Tests that expected 403 for REVIEW now expect 202 with the same no-dispatch assertions. Scope guards are updated.
13.4 README and `docs/kiro-usage.md` record decisions and actual results.
