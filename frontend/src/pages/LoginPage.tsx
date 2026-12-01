import { type FormEvent, useState } from "react";
import { ShieldCheck } from "lucide-react";
import { LoginError } from "../api/auth";
import { Button, Notice } from "../components/ui/primitives";
import { Field, Input } from "../components/ui/forms";

const MESSAGES = {
  invalid: "Sign-in failed. Check your username and password.",
  rate_limited: "Too many attempts. Try again later.",
  unavailable: "Sign-in is unavailable right now.",
} as const;

export function LoginPage({ onSignIn, expired }: { onSignIn: (username: string, password: string) => Promise<void>; expired: boolean }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSignIn(username, password);
    } catch (failure) {
      setError(MESSAGES[failure instanceof LoginError ? failure.kind : "unavailable"]);
      setPassword("");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="flex min-h-screen items-center justify-center p-6">
      <form onSubmit={submit} className="w-full max-w-sm space-y-4 rounded-lg border border-zinc-800 bg-zinc-900/70 p-6">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-5 w-5 text-indigo-400" aria-hidden />
          <h1 className="text-lg font-semibold text-zinc-50">Warden administrator sign-in</h1>
        </div>
        {expired && <Notice tone="warn">Your session has expired. Sign in again to continue.</Notice>}
        <Field label="Username" htmlFor="login-username">
          <Input id="login-username" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required />
        </Field>
        <Field label="Password" htmlFor="login-password">
          <Input id="login-password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
        </Field>
        {error && <p role="alert" className="text-sm text-rose-300">{error}</p>}
        <Button type="submit" variant="primary" disabled={busy} className="w-full justify-center">{busy ? "Signing in…" : "Sign in"}</Button>
        <p className="text-xs text-zinc-500">{import.meta.env.PROD ? "Local evaluation build" : "Development build"}. Not production ready.</p>
      </form>
    </div>
  );
}
