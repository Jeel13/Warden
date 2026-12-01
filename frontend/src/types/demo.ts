import type { Decision, ExecutionStatus } from "./api";

export type StepState = "ready" | "locked" | "running" | "done" | "awaiting_decision" | "failed" | "unknown" | "interrupted" | "waiting_for_customer";
export type Actor = "scout" | "assistant" | "customer" | "reviewer" | "operator";

export interface PlannedCall { actor: Actor; method: string; path: string; body?: Record<string, unknown>; credential?: string }
export interface GatewayRecord {
  request_id: string; decision: Decision | null; reason_code: string | null; error_code: string | null;
  execution_status: ExecutionStatus; upstream_status: number | null; operation_id: string | null; origin: string;
}
export interface RecordedCall {
  actor: Actor; method: string; path: string; status: number; request_id: string | null; at: string;
  body: unknown; request_body?: Record<string, unknown>; credential?: string; gateway?: GatewayRecord | null;
}
export interface DecisionRecord {
  verb: "approve" | "reject"; state: "running" | "done" | "unknown"; at: string; finished_at?: string; note?: string;
  error_code?: string | null; approval_status?: string | null; status_reason?: string | null;
  execution_request_id?: string | null; execution_status?: ExecutionStatus | null; upstream_status?: number | null;
}
export interface DemoApproval {
  id: string; status: string; status_reason: string | null; operation_id: string; method: string;
  body: { amount_cents?: number; currency?: string }; review_requirements: { policy_id: string; rule_id: string }[];
  expires_at: string; decided_by: string | null; execution_request_id: string | null; execution_status: ExecutionStatus | null;
  upstream_status: number | null;
}
export interface DemoStep {
  id: string; actor: Actor; decision: "approve" | "reject" | null; plan: PlannedCall[]; state: StepState;
  calls?: RecordedCall[]; approval_id?: string; approval?: DemoApproval | null; decision_record?: DecisionRecord | null;
  output?: Record<string, string>; note?: string; task_id?: string; idempotency_key?: string;
}
export interface DemoSession {
  status: string; expires_at: string; last_seen_at: string; idle_timeout_seconds: number; csrf_token: string;
  customer: { username: string | null; password: string | null };
  fixtures: { customers: { own: string; other: string } | null; orders: { own: number; other: number } | null };
  agents: Record<"scout" | "assistant", { name: string; agent_type: string; client: string }>;
  consent_path: string | null; delegation_id: string | null; steps: DemoStep[]; next_step: string | null; completed: boolean;
}
/** A step or decision response. `decision` here is the visitor's recorded decision, if any. */
export interface StepResult extends Omit<DemoStep, "id" | "plan" | "actor" | "decision"> {
  step: string; replayed: boolean; decision?: DecisionRecord | null;
}
export interface Budget { budget_cents: number | null; used_cents: number; consumed_cents: number; reserved_cents: number;
  unknown_cents: number; released_cents: number; available_cents: number | null }
export interface DemoDelegation {
  id: string; status: string; subject: string; operations: string[]; budget_cents: number | null; budget_used_cents: number;
  max_amount_cents: number | null; expires_at: string; revoked_at: string | null; budget: Budget;
  tasks: { id: string; status: string; budget_cents: number | null; budget_used_cents: number; max_amount_cents: number | null;
           budget: Budget }[];
}
export interface Availability { available: boolean; retry_after_seconds: number | null; reason: "busy" | "capacity" | null }
