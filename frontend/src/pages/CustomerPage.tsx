import { useState } from "react";
import { customerLogin, ownDelegations, revokeDelegation } from "../api/customer";
import { CustomerLogin } from "../components/CustomerLogin";
import type { CustomerDelegation } from "../types/customer";

const ORGANIZATION_SLUG = "merchanthub-demo";

export function CustomerPage() {
  const [csrf, setCsrf] = useState<string | null>(null);
  const [delegations, setDelegations] = useState<CustomerDelegation[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function signIn(username: string, password: string) {
    const session = await customerLogin(username, password, null, ORGANIZATION_SLUG);
    setCsrf(session.csrf_token);
    setDelegations(await ownDelegations());
  }

  async function revoke(id: string) {
    if (!csrf) return;
    try {
      await revokeDelegation(id, csrf);
      setDelegations(await ownDelegations());
    } catch {
      setError("The delegation could not be revoked.");
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 p-6 text-slate-900 [color-scheme:light]">
      {!delegations ? (
        <CustomerLogin title="Manage agent access" onSignIn={signIn} />
      ) : (
        <section className="w-full max-w-2xl space-y-4 rounded border border-slate-200 bg-white p-6 text-sm">
          <h1 className="text-xl font-semibold">Agents acting for you</h1>
          {error && <p role="alert" className="text-red-700">{error}</p>}
          {delegations.length === 0 && <p>No delegations.</p>}
          <ul className="space-y-3">
            {delegations.map((d) => (
              <li key={d.id} className="rounded border border-slate-200 p-3">
                <p><strong>{d.status}</strong> · expires {new Date(d.expires_at).toLocaleString()}</p>
                <p>{d.operations.join(", ")}</p>
                <p>Budget used: {d.budget_used_cents} of {d.budget_cents ?? 0} cents</p>
                {d.status === "active" && (
                  <button onClick={() => void revoke(d.id)} className="mt-2 rounded border border-red-300 px-3 py-1 text-red-700">Revoke</button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
