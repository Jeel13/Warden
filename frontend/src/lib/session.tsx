import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { fetchSession, login, logout } from "../api/auth";
import { setUnauthorizedHandler } from "../api/client";
import type { SessionInfo } from "../types/auth";

/** Administrator session state, in memory only. A 401 from any admin API ends it ("session expired"). */
type State = { status: "loading" } | { status: "anonymous"; expired: boolean } | { status: "authenticated"; session: SessionInfo };

interface SessionApi {
  state: State;
  signIn: (username: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const Context = createContext<SessionApi | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<State>({ status: "loading" });
  useEffect(() => {
    let cancelled = false;
    fetchSession().then(
      (session) => !cancelled && setState(session ? { status: "authenticated", session } : { status: "anonymous", expired: false }),
      () => !cancelled && setState({ status: "anonymous", expired: false }),
    );
    setUnauthorizedHandler(() => setState((s) => (s.status === "authenticated" ? { status: "anonymous", expired: true } : s)));
    return () => {
      cancelled = true;
      setUnauthorizedHandler(null);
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
      setState({ status: "anonymous", expired: false });
    }
  }, [state]);
  return <Context.Provider value={{ state, signIn, signOut }}>{children}</Context.Provider>;
}

export function useSessionState(): SessionApi {
  const value = useContext(Context);
  if (!value) throw new Error("SessionProvider missing");
  return value;
}

/** For authenticated pages: the session and its in-memory CSRF token. */
export function useAdmin(): SessionInfo {
  const { state } = useSessionState();
  if (state.status !== "authenticated") throw new Error("not authenticated");
  return state.session;
}
