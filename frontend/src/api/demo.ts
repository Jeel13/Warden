/** Visitor APIs of the hosted demonstration. The visitor cookie is HttpOnly; the CSRF token is held in memory only.
 * Nothing here can name a path, method, body or credential to forward: steps are fixed on the server. */
import type { RequestDetail, RequestSummary } from "../types/api";
import type { Availability, DemoApproval, DemoDelegation, DemoSession, StepResult } from "../types/demo";

const BASE = "/api/v1/demo";

export class DemoError extends Error {
  constructor(readonly status: number, readonly code: string, readonly requestId: string | null, readonly retryAfter: number | null) {
    super(code);
  }
}

async function call<T>(method: string, path: string, opts: { body?: unknown; csrf?: string } = {}): Promise<T> {
  const headers: Record<string, string> = {};
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.csrf) headers["X-CSRF-Token"] = opts.csrf;
  let response: Response;
  try {
    response = await fetch(BASE + path, { method, credentials: "same-origin", headers,
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body) });
  } catch {
    throw new DemoError(0, "network_error", null, null);
  }
  const payload: unknown = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    const e = (payload as { error?: { code?: string; request_id?: string; retry_after_seconds?: number } } | null)?.error;
    const header = Number(response.headers.get("retry-after"));
    throw new DemoError(response.status, e?.code ?? `http_${response.status}`, e?.request_id ?? response.headers.get("x-request-id"),
      e?.retry_after_seconds ?? (Number.isFinite(header) && header > 0 ? header : null));
  }
  return payload as T;
}

export const demo = {
  availability: () => call<Availability>("GET", "/availability"),
  acquire: (accessCode: string) => call<DemoSession>("POST", "/session", { body: { access_code: accessCode } }),
  session: () => call<DemoSession>("GET", "/session"),
  end: (csrf: string) => call<null>("POST", "/session/end", { csrf }),
  step: (name: string, csrf: string) => call<StepResult>("POST", `/steps/${encodeURIComponent(name)}`, { csrf }),
  decide: (approvalId: string, verb: "approve" | "reject", csrf: string) =>
    call<StepResult>("POST", `/approvals/${encodeURIComponent(approvalId)}/${verb}`, { csrf }),
  requests: () => call<RequestSummary[]>("GET", "/requests"),
  request: (id: string) => call<RequestDetail>("GET", `/requests/${encodeURIComponent(id)}`),
  approval: (id: string) => call<DemoApproval>("GET", `/approvals/${encodeURIComponent(id)}`),
  delegation: () => call<{ delegation: DemoDelegation | null }>("GET", "/delegation"),
};

const MESSAGES: Record<string, string> = {
  network_error: "Warden is unreachable. Check your connection and try again.",
  invalid_access_code: "That access code is not valid.",
  demo_busy: "Another judge is using the demonstration right now.",
  demo_session_ended: "This demonstration session has ended.",
  demo_unavailable: "The demonstration is not available right now. Please try again in a few minutes.",
  demo_capacity_reached: "The demonstration has reached its session limit for now.",
  demo_step_out_of_order: "Complete the previous steps first.",
  demo_step_in_progress: "Another step is still running. Please wait a moment.",
  rate_limited: "Too many attempts. Please wait a minute.",
  csrf_failed: "The request was refused. Reload the page and try again.",
  validation_error: "Enter the access code you were given.",
};

export function explain(error: unknown): string {
  if (error instanceof DemoError) return MESSAGES[error.code] ?? `Request failed (${error.code}).`;
  return "Unexpected error.";
}
