export type ApprovalStatus = "pending" | "rejected" | "expired" | "invalidated" | "executing" | "executed" | "failed" | "unknown";

export const APPROVAL_STATUSES: ApprovalStatus[] = [
  "pending", "rejected", "expired", "invalidated", "executing", "executed", "failed", "unknown",
];

export interface ReviewRequirement {
  policy_id: string;
  policy_version: number;
  rule_id: string;
  [key: string]: unknown;
}

export interface Approval {
  id: string;
  status: ApprovalStatus;
  status_reason: string | null;
  agent: { id: string; name: string; agent_type: string };
  service: { id: string; slug: string; name: string };
  operation_id: string;
  method: string;
  path_params: Record<string, string>;
  body: Record<string, unknown> | null;
  delegation_id: string | null;
  task_grant_id: string | null;
  review_requirements: ReviewRequirement[];
  policy_snapshot: { policy_id: string; version: number }[];
  created_at: string;
  expires_at: string;
  decided_by: string | null;
  decided_at: string | null;
  decision_note: string | null;
  api_request_id: string;
  execution_request_id: string | null;
  execution_status: string | null;
  upstream_status: number | null;
}
