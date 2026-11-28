import { useCallback, useEffect, useState } from "react";
import { fetchSession, login, logout } from "../api/auth";
import type { SessionState } from "../types/auth";

/** Session state lives in memory. Nothing is written to localStorage or sessionStorage. */
export function useSession() {
  const [state, setState] = useState<SessionState>({ status: "loading" });

  useEffect(() => {
    let cancelled = false;
    fetchSession()
      .then((session) => {
        if (!cancelled) setState(session ? { status: "authenticated", session } : { status: "anonymous" });
      })
      .catch(() => {
        if (!cancelled) setState({ status: "anonymous" });
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const signIn = useCallback(async (username: string, password: string) => {
    const session = await login(username, password);
    setState({ status: "authenticated", session });
  }, []);

  const signOut = useCallback(async () => {
    if (state.status !== "authenticated") return;
    try {
      await logout(state.session.csrf_token);
    } finally {
      setState({ status: "anonymous" });
    }
  }, [state]);

  return { state, signIn, signOut };
}
