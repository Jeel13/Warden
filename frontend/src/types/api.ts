export type Decision = "ALLOW" | "DENY" | "REVIEW";
export type ExecutionStatus = "not_dispatched" | "dispatching" | "confirmed_response" | "failed_pre_dispatch" | "unknown";

export interface Agent {
  id: string; name: string; description: string | null; agent_type: "independent" | "delegated";
  status: "active" | "suspended" | "revoked"; created_at: string; updated_at: string;
}
export interface Credential {
  id: string; agent_id: string; label: string | null; created_at: string; expires_at: string; revoked_at: string | null;
  status: "active" | "expired" | "revoked"; purpose: "independent" | "bootstrap" | "delegated" | "task";
}
export interface CredentialIssued extends Credential { token: string }
export interface Service {
  id: string; name: string; slug: string; upstream_base_url: string; auth_config: Record<string, unknown>;
  enabled: boolean; timeout_ms: number; created_at: string; updated_at: string;
}
export interface Endpoint {
  id: string; service_id: string; operation_id: string; method: string; path_template: string;
  resource_context: Record<string, unknown> | null; request_schema: Record<string, unknown> | null;
  risk_level: string; enabled: boolean; created_at: string; updated_at: string;
  execution_control?: { requires_task: boolean; budget_field: string | null; no_effect_statuses: number[] } | null;
}
export interface Rule { id: string; effect: "allow" | "deny" | "review"; conditions: Record<string, unknown>[] }
export interface Policy {
  id: string; service_id: string; name: string; description: string | null; version: number; enabled: boolean;
  target: { agent_ids: string[]; operation_ids: string[]; agent_type?: "independent" | "delegated" };
  rules: Rule[]; created_by: string | null; created_at: string; updated_at: string;
}
export interface Delegation {
  id: string; agent_id: string; service_id: string; subject: string; operations: string[];
  resource_constraints: Record<string, string[]>; budget_cents: number | null; budget_used_cents: number;
  max_amount_cents: number | null; status: string; expires_at: string; created_at: string; revoked_at: string | null;
  revoked_by: string | null;
}
export interface TaskGrant {
  id: string; delegation_id: string; agent_id: string; operations: string[]; resource_constraints: Record<string, string[]>;
  budget_cents: number | null; budget_used_cents: number; max_amount_cents: number | null; max_budget_operations: number;
  budget_operations_used: number; status: string; expires_at: string; created_at: string; completed_at: string | null;
  revoked_at: string | null;
}
export interface Reservation {
  id: string; amount_cents: number; status: "reserved" | "consumed" | "released" | "unknown"; api_request_id: string;
  task_grant_id: string | null; created_at: string; settled_at: string | null;
}
export interface Budget {
  budget_cents: number | null; used_cents: number; consumed_cents: number; reserved_cents: number; unknown_cents: number;
  released_cents: number; available_cents: number | null; reservations: Reservation[];
  operations?: { max: number; used: number; remaining: number };
}
export interface Summary {
  window: string; since: string; generated_at: string;
  agents: { active: number; suspended: number; revoked: number; total: number };
  services: { registered: number; enabled: number }; policies: { enabled: number };
  requests: { total: number; allow: number; deny: number; review: number; rejected: number };
  approval_executions: { total: number }; outcomes: { unknown: number; unrecorded: number };
  approvals: { pending: number; executing: number; unknown: number }; delegations: { active: number }; tasks: { active: number };
}
export interface Bucket { start: string; allow: number; deny: number; review: number; rejected: number }
export interface Activity { window: string; bucket: "hour" | "day"; buckets: Bucket[] }
export interface RequestSummary {
  id: string; created_at: string; completed_at: string | null; origin: "agent" | "approval_execution";
  agent: { id: string; name: string; agent_type: string }; credential: { id: string; purpose: string };
  service: { id: string; slug: string; name: string } | null; operation_id: string | null; method: string;
  decision: Decision | null; reason_code: string | null; error_code: string | null; execution_status: ExecutionStatus;
  upstream_status: number | null; latency_ms: number | null; delegation_id: string | null; task_grant_id: string | null;
  approval: { id: string; status: string; role: "original" | "execution" } | null;
  dispatch: "no" | "not_sent" | "sent" | "possibly"; trace_available: boolean;
}
export type StageStatus = "passed" | "failed" | "review" | "pending" | "not_applicable" | "unknown" | "not_reached";
export interface RequestDetail extends RequestSummary {
  evidence: { policy_id: string; policy_version: number; rule_id: string; effect: string; policy_name: string | null }[];
  explanation: string | null; external_reason_code: string | null;
  reservation: { id: string; amount_cents: number; status: string; delegation_id: string; task_grant_id: string | null;
    created_at: string; settled_at: string | null } | null;
  delegation: { id: string; status: string; customer_reference: string | null } | null;
  task: { id: string; status: string } | null;
  audit_events: { id: string; event_type: string; created_at: string; actor_type: string; metadata: Record<string, unknown> }[];
  trace: { available: boolean; version?: number; stages: { stage: string; status: StageStatus; recorded: boolean }[] };
}
export interface AuditEvent {
  id: string; created_at: string; event_type: string; category: string;
  actor: { type: string; id: string | null; name: string | null }; target_type: string | null; target_id: string | null;
  request_id: string | null; metadata: Record<string, unknown>; details?: unknown;
}
