export interface CustomerSession {
  subject: string;
  /** Kept in memory only. Sent as X-CSRF-Token on customer mutations. */
  csrf_token: string;
  consent_session_id: string | null;
}

export interface ConsentView {
  id: string;
  status: "pending" | "approved" | "rejected" | "exchanged" | "expired";
  agent: { name: string; agent_type: string };
  service: { name: string; slug: string };
  operations: string[];
  resource_constraints: Record<string, string[]>;
  limits: { budget_cents?: number; max_amount_cents?: number };
  delegation_ttl_seconds: number;
  expires_at: string;
  scope_hash: string;
}

export interface CustomerDelegation {
  id: string;
  operations: string[];
  resource_constraints: Record<string, string[]>;
  budget_cents: number | null;
  budget_used_cents: number;
  max_amount_cents: number | null;
  status: string;
  expires_at: string;
  revoked_by: string | null;
}
