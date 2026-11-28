import type { LoginFailure, SessionInfo } from "../types/auth";

const BASE = "/api/v1/auth"; // same-origin through the Vite proxy; the session cookie is HttpOnly

export class LoginError extends Error {
  constructor(readonly kind: LoginFailure) {
    super(kind);
  }
}

export async function fetchSession(): Promise<SessionInfo | null> {
  const response = await fetch(`${BASE}/me`, { credentials: "same-origin" });
  if (response.status === 401) return null;
  if (!response.ok) throw new Error("session check failed");
  return (await response.json()) as SessionInfo;
}

export async function login(username: string, password: string): Promise<SessionInfo> {
  let response: Response;
  try {
    response = await fetch(`${BASE}/login`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
  } catch {
    throw new LoginError("unavailable");
  }
  if (response.ok) return (await response.json()) as SessionInfo;
  if (response.status === 429) throw new LoginError("rate_limited");
  if (response.status === 401 || response.status === 422) throw new LoginError("invalid");
  throw new LoginError("unavailable");
}

export async function logout(csrfToken: string): Promise<void> {
  const response = await fetch(`${BASE}/logout`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "X-CSRF-Token": csrfToken },
  });
  if (!response.ok && response.status !== 401) throw new Error("logout failed");
}
