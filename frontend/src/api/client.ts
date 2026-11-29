/** One fetch client for administrator APIs. Same origin through the Vite proxy; the session cookie is HttpOnly.
 * The CSRF token is passed in from memory for state-changing requests. Nothing is stored or logged. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly requestId: string | null,
    readonly reasonCode: string | null = null,
    readonly detail: string | null = null,
  ) {
    super(code);
  }
}

let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(handler: (() => void) | null) {
  onUnauthorized = handler;
}

type Query = Record<string, string | number | null | undefined>;

export async function api<T>(method: string, path: string, opts: { body?: unknown; csrf?: string; query?: Query } = {}): Promise<T> {
  const url = new URL(path, window.location.origin);
  for (const [k, v] of Object.entries(opts.query ?? {})) if (v !== null && v !== undefined && v !== "") url.searchParams.set(k, String(v));
  const headers: Record<string, string> = {};
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.csrf) headers["X-CSRF-Token"] = opts.csrf;
  let response: Response;
  try {
    response = await fetch(url.pathname + url.search, {
      method,
      credentials: "same-origin",
      headers,
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    });
  } catch {
    throw new ApiError(0, "network_error", null);
  }
  const payload: unknown = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    const error = (payload as { error?: { code?: string; request_id?: string; reason_code?: string; detail?: string } } | null)?.error;
    if (response.status === 401 && path.startsWith("/api/v1/") && !path.startsWith("/api/v1/auth/login")) onUnauthorized?.();
    throw new ApiError(response.status, error?.code ?? `http_${response.status}`, error?.request_id ?? response.headers.get("x-request-id"),
      error?.reason_code ?? null, typeof error?.detail === "string" ? error.detail : null);
  }
  return payload as T;
}

const MESSAGES: Record<string, string> = {
  network_error: "Warden is unreachable.",
  unauthorized: "Your session has ended. Sign in again.",
  csrf_failed: "The request was refused (stale session token). Reload and try again.",
  not_found: "Not found in this organization.",
  validation_error: "The request was not valid.",
  version_conflict: "Someone else changed this since you loaded it.",
  invalid_transition: "That change is not allowed in the current state.",
  dependency_unavailable: "A required dependency is unavailable. Nothing was executed.",
};

export function describe(error: unknown): string {
  if (error instanceof ApiError) return MESSAGES[error.code] ?? `Request failed (${error.code}).`;
  return "Unexpected error.";
}
