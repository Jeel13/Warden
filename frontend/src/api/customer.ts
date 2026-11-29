import type { ConsentView, CustomerDelegation, CustomerSession } from "../types/customer";

const BASE = "/api/v1/customer"; // same origin through the Vite proxy; the customer cookie is HttpOnly

export class CustomerApiError extends Error {
  constructor(readonly status: number) {
    super(`request failed: ${status}`);
  }
}

async function call<T>(method: string, path: string, body?: unknown, csrf?: string): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (csrf) headers["X-CSRF-Token"] = csrf;
  const response = await fetch(BASE + path, {
    method,
    credentials: "same-origin",
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new CustomerApiError(response.status);
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}

export const customerLogin = (username: string, password: string, consentSessionId: string | null, organizationSlug?: string) =>
  call<CustomerSession>("POST", "/login", {
    username,
    password,
    ...(consentSessionId ? { consent_session_id: consentSessionId } : { organization_slug: organizationSlug }),
  });
export const customerSession = () => call<CustomerSession>("GET", "/session");
export const fetchConsent = (id: string) => call<ConsentView>("GET", `/consents/${id}`);
export const decideConsent = (id: string, approve: boolean, scopeHash: string, csrf: string) =>
  call<{ status: string }>("POST", `/consents/${id}/${approve ? "approve" : "reject"}`, { scope_hash: scopeHash }, csrf);
export const ownDelegations = () => call<CustomerDelegation[]>("GET", "/delegations");
export const revokeDelegation = (id: string, csrf: string) => call<CustomerDelegation>("POST", `/delegations/${id}/revoke`, undefined, csrf);
