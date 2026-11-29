import type {
  Activity, Agent, AuditEvent, Budget, Credential, CredentialIssued, Delegation, Endpoint, Policy, RequestDetail, RequestSummary,
  Service, Summary, TaskGrant,
} from "../types/api";
import type { Approval, ApprovalStatus } from "../types/approvals";
import { api } from "./client";

export const PAGE = 50;
type Q = Record<string, string | number | null | undefined>;

export const dashboard = {
  summary: (window: string) => api<Summary>("GET", "/api/v1/dashboard/summary", { query: { window } }),
  activity: (window: string) => api<Activity>("GET", "/api/v1/dashboard/activity", { query: { window } }),
};

export const requests = {
  list: (query: Q) => api<RequestSummary[]>("GET", "/api/v1/gateway-requests", { query: { limit: PAGE, ...query } }),
  get: (id: string) => api<RequestDetail>("GET", `/api/v1/gateway-requests/${encodeURIComponent(id)}`),
};

export const audit = {
  list: (query: Q) => api<AuditEvent[]>("GET", "/api/v1/audit-events", { query: { limit: PAGE, ...query } }),
  get: (id: string) => api<AuditEvent>("GET", `/api/v1/audit-events/${encodeURIComponent(id)}`),
};

export const agents = {
  list: () => api<Agent[]>("GET", "/api/v1/agents", { query: { limit: 100 } }),
  get: (id: string) => api<Agent>("GET", `/api/v1/agents/${encodeURIComponent(id)}`),
  create: (body: { name: string; description?: string | null; agent_type: string }, csrf: string) =>
    api<Agent>("POST", "/api/v1/agents", { body, csrf }),
  lifecycle: (id: string, action: "suspend" | "reactivate" | "revoke", csrf: string) =>
    api<Agent>("POST", `/api/v1/agents/${encodeURIComponent(id)}/${action}`, { csrf }),
  credentials: (id: string) => api<Credential[]>("GET", `/api/v1/agents/${encodeURIComponent(id)}/credentials`),
  issue: (id: string, body: { label?: string | null; ttl_seconds?: number | null }, csrf: string) =>
    api<CredentialIssued>("POST", `/api/v1/agents/${encodeURIComponent(id)}/credentials`, { body, csrf }),
  revokeCredential: (id: string, credentialId: string, csrf: string) =>
    api<Credential>("POST", `/api/v1/agents/${encodeURIComponent(id)}/credentials/${encodeURIComponent(credentialId)}/revoke`, { body: {}, csrf }),
};

export const services = {
  list: () => api<Service[]>("GET", "/api/v1/services", { query: { limit: 100 } }),
  get: (id: string) => api<Service>("GET", `/api/v1/services/${encodeURIComponent(id)}`),
  update: (id: string, body: { name?: string; enabled?: boolean; timeout_ms?: number }, csrf: string) =>
    api<Service>("PATCH", `/api/v1/services/${encodeURIComponent(id)}`, { body, csrf }),
  endpoints: (id: string) => api<Endpoint[]>("GET", `/api/v1/services/${encodeURIComponent(id)}/endpoints`, { query: { limit: 100 } }),
  updateEndpoint: (id: string, endpointId: string, body: { enabled?: boolean; risk_level?: string }, csrf: string) =>
    api<Endpoint>("PATCH", `/api/v1/services/${encodeURIComponent(id)}/endpoints/${encodeURIComponent(endpointId)}`, { body, csrf }),
};

export const policies = {
  list: () => api<Policy[]>("GET", "/api/v1/policies", { query: { limit: 100 } }),
  get: (id: string) => api<Policy>("GET", `/api/v1/policies/${encodeURIComponent(id)}`),
  create: (body: unknown, csrf: string) => api<Policy>("POST", "/api/v1/policies", { body, csrf }),
  update: (id: string, body: unknown, csrf: string) => api<Policy>("PATCH", `/api/v1/policies/${encodeURIComponent(id)}`, { body, csrf }),
  setEnabled: (id: string, enabled: boolean, expectedVersion: number, csrf: string) =>
    api<Policy>("POST", `/api/v1/policies/${encodeURIComponent(id)}/${enabled ? "enable" : "disable"}`,
      { body: { expected_version: expectedVersion }, csrf }),
};

export const delegations = {
  list: () => api<Delegation[]>("GET", "/api/v1/delegations", { query: { limit: 100 } }),
  get: (id: string) => api<Delegation>("GET", `/api/v1/delegations/${encodeURIComponent(id)}`),
  budget: (id: string) => api<Budget>("GET", `/api/v1/delegations/${encodeURIComponent(id)}/budget`),
  revoke: (id: string, csrf: string) => api<Delegation>("POST", `/api/v1/delegations/${encodeURIComponent(id)}/revoke`, { csrf }),
};

export const tasks = {
  list: () => api<TaskGrant[]>("GET", "/api/v1/task-grants", { query: { limit: 100 } }),
  get: (id: string) => api<TaskGrant>("GET", `/api/v1/task-grants/${encodeURIComponent(id)}`),
  budget: (id: string) => api<Budget>("GET", `/api/v1/task-grants/${encodeURIComponent(id)}/budget`),
  revoke: (id: string, csrf: string) => api<TaskGrant>("POST", `/api/v1/task-grants/${encodeURIComponent(id)}/revoke`, { csrf }),
};

export const approvals = {
  list: (status: ApprovalStatus | null, offset = 0) =>
    api<Approval[]>("GET", "/api/v1/approvals", { query: { status, limit: PAGE, offset } }),
  pendingCount: async () => (await api<Approval[]>("GET", "/api/v1/approvals", { query: { status: "pending", limit: 100 } })).length,
  get: (id: string) => api<Approval>("GET", `/api/v1/approvals/${encodeURIComponent(id)}`),
  decide: (id: string, approve: boolean, csrf: string, note: string) =>
    api<Approval>("POST", `/api/v1/approvals/${encodeURIComponent(id)}/${approve ? "approve" : "reject"}`,
      { body: note.trim() ? { note: note.trim() } : {}, csrf }),
};
