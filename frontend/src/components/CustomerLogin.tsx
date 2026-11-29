import { FormEvent, useState } from "react";
import { CustomerApiError } from "../api/customer";

export function CustomerLogin({ title, onSignIn }: { title: string; onSignIn: (u: string, p: string) => Promise<void> }) {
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
      const status = failure instanceof CustomerApiError ? failure.status : 0;
      setError(status === 429 ? "Too many attempts. Try again later." : status === 401 ? "Sign-in failed." : "Sign-in is unavailable right now.");
      setPassword("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="w-full max-w-sm space-y-4 rounded border border-slate-200 bg-white p-6">
      <h1 className="text-xl font-semibold">{title}</h1>
      <p className="text-sm text-slate-600">Sign in with your MerchantHub account. Warden does not store your password.</p>
      <label className="block text-sm">
        Customer ID
        <input className="mt-1 w-full rounded border border-slate-300 px-3 py-2" value={username}
          onChange={(e) => setUsername(e.target.value)} autoComplete="username" required />
      </label>
      <label className="block text-sm">
        Password
        <input className="mt-1 w-full rounded border border-slate-300 px-3 py-2" type="password" value={password}
          onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
      </label>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      <button type="submit" disabled={busy} className="w-full rounded bg-slate-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
        {busy ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}
