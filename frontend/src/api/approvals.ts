import type { Approval, ApprovalStatus } from "../types/approvals";

const BASE = "/api/v1/approvals"; // same origin through the Vite proxy; the admin session cookie is HttpOnly

export class ApprovalApiError extends Error {
  constructor(readonly status: number, readonly code: string | null) {
    super(`request failed: ${status}`);
  }
}

async function call<T>(method: string, path: string, csrf?: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (csrf) headers["X-CSRF-Token"] = csrf;
  const response = await fetch(BASE + path, {
    method,
    credentials: "same-origin",
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const payload: unknown = await response.json().catch(() => null);
  // A 500 with an approval body means the execution outcome could not be recorded; show it, don't hide it.
  if (!response.ok && !(response.status === 500 && payload && typeof payload === "object" && "status" in payload)) {
    const code = (payload as { error?: { code?: string } } | null)?.error?.code ?? null;
    throw new ApprovalApiError(response.status, code);
  }
  return payload as T;
}

export const PAGE_SIZE = 50;

export const listApprovals = (status: ApprovalStatus | null, offset = 0) => {
  const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
  if (status) query.set("status", status);
  return call<Approval[]>("GET", `?${query.toString()}`);
};

export const countPending = async () => (await call<Approval[]>("GET", "?status=pending&limit=100")).length;

export const getApproval = (id: string) => call<Approval>("GET", `/${id}`);

export const decideApproval = (id: string, approve: boolean, csrf: string, note: string) =>
  call<Approval>("POST", `/${id}/${approve ? "approve" : "reject"}`, csrf, note.trim() ? { note: note.trim() } : {});
