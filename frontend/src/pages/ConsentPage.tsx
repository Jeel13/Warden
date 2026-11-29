import { useState } from "react";
import { CustomerApiError, customerLogin, decideConsent, fetchConsent } from "../api/customer";
import { CustomerLogin } from "../components/CustomerLogin";
import type { ConsentView } from "../types/customer";

const dollars = (cents?: number | null) => (cents == null ? "none" : `$${(cents / 100).toFixed(2)}`);

export function ConsentPage({ consentId }: { consentId: string }) {
  const [csrf, setCsrf] = useState<string | null>(null);
  const [consent, setConsent] = useState<ConsentView | null>(null);
  const [outcome, setOutcome] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function signIn(username: string, password: string) {
    const session = await customerLogin(username, password, consentId);
    setCsrf(session.csrf_token);
    setConsent(await fetchConsent(consentId));
  }

  async function decide(approve: boolean) {
    if (!consent || !csrf) return;
    setBusy(true);
    try {
      const result = await decideConsent(consentId, approve, consent.scope_hash, csrf);
      setOutcome(result.status === "approved" ? "Access approved. You can close this page." : "Request rejected.");
    } catch (failure) {
      const status = failure instanceof CustomerApiError ? failure.status : 0;
      setOutcome(status === 409 ? "This request can no longer be approved, or your account is not entitled to it." : "The decision could not be recorded.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 p-6 text-slate-900 [color-scheme:light]">
      {!consent ? (
        <CustomerLogin title="Review an access request" onSignIn={signIn} />
      ) : (
        <section className="w-full max-w-lg space-y-4 rounded border border-slate-200 bg-white p-6 text-sm">
          <h1 className="text-xl font-semibold">{consent.agent.name} requests access</h1>
          <p>
            Agent <strong>{consent.agent.name}</strong> ({consent.agent.agent_type}) asks to act for you in{" "}
            <strong>{consent.service.name}</strong>.
          </p>
          <div>
            <h2 className="font-medium">Operations</h2>
            <ul className="list-disc pl-6">{consent.operations.map((op) => <li key={op}>{op}</li>)}</ul>
          </div>
          <div>
            <h2 className="font-medium">Restricted to</h2>
            {Object.keys(consent.resource_constraints).length === 0 ? (
              <p>Your own resources only (no further restriction).</p>
            ) : (
              <ul className="list-disc pl-6">
                {Object.entries(consent.resource_constraints).map(([type, ids]) => <li key={type}>{type}: {ids.join(", ")}</li>)}
              </ul>
            )}
          </div>
          <p>Total budget: {dollars(consent.limits.budget_cents)}. Largest single amount: {dollars(consent.limits.max_amount_cents)}.</p>
          <p>Access lasts {Math.round(consent.delegation_ttl_seconds / 60)} minutes after approval. This request expires {new Date(consent.expires_at).toLocaleString()}.</p>
          {outcome ? (
            <p role="status" className="rounded bg-slate-100 p-3">{outcome}</p>
          ) : consent.status !== "pending" ? (
            <p role="status" className="rounded bg-slate-100 p-3">This request is {consent.status}.</p>
          ) : (
            <div className="flex gap-3">
              <button disabled={busy} onClick={() => void decide(true)} className="rounded bg-emerald-700 px-4 py-2 font-medium text-white disabled:opacity-50">Approve all</button>
              <button disabled={busy} onClick={() => void decide(false)} className="rounded border border-slate-300 px-4 py-2 disabled:opacity-50">Reject</button>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
