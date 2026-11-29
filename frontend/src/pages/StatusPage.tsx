import { useCallback, useEffect, useState } from "react";
import { countPending } from "../api/approvals";
import { HealthBadge } from "../components/HealthBadge";
import { Nav, type Section } from "../components/Nav";
import { useHealth } from "../hooks/useHealth";
import type { SessionInfo } from "../types/auth";
import { ApprovalsPage } from "./ApprovalsPage";

export function StatusPage({ session, onSignOut }: { session: SessionInfo; onSignOut: () => void }) {
  const { live, ready } = useHealth();
  const [section, setSection] = useState<Section>("status");
  const [pending, setPending] = useState<number | null>(null);
  const refreshPending = useCallback(() => {
    countPending().then(setPending, () => setPending(null));
  }, []);
  useEffect(refreshPending, [refreshPending, section]);
  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="flex items-center justify-between border-b border-slate-200 bg-white px-6 py-4">
        <h1 className="text-xl font-semibold">Warden</h1>
        <div className="flex items-center gap-4 text-sm">
          <span>
            {session.administrator.username} · {session.organization.name}
          </span>
          <button onClick={onSignOut} className="rounded border border-slate-300 px-3 py-1">
            Sign out
          </button>
        </div>
      </header>
      <Nav current={section} onSelect={setSection} pending={pending} />
      {section === "approvals" ? (
        <main className="mx-auto max-w-5xl space-y-4 px-6 py-8">
          <p className="text-sm text-slate-700">
            Pending approvals: <strong>{pending === null ? "…" : pending >= 100 ? "100+" : pending}</strong>
          </p>
          <ApprovalsPage csrf={session.csrf_token} onChanged={refreshPending} />
        </main>
      ) : (
        <main className="mx-auto max-w-xl space-y-4 px-6 py-8">
          <p className="rounded border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
            Signed in. Approvals are available above; other management pages are not built yet, so use the API.
            This is a development build.
          </p>
          <section aria-label="Backend health" className="space-y-2">
            <HealthBadge label="Backend live" state={live} />
            <HealthBadge label="Backend ready (database)" state={ready} />
          </section>
        </main>
      )}
    </div>
  );
}
