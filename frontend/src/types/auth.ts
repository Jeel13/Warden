export interface SessionInfo {
  administrator: { id: string; username: string };
  organization: { id: string; slug: string; name: string };
  /** Kept in memory only. Sent as X-CSRF-Token on state-changing requests. */
  csrf_token: string;
  expires_at?: string | null;
}

export type SessionState =
  | { status: "loading" }
  | { status: "anonymous" }
  | { status: "authenticated"; session: SessionInfo };

export type LoginFailure = "invalid" | "rate_limited" | "unavailable";
