import { HealthBadge } from "../components/HealthBadge";
import { Nav } from "../components/Nav";
import { useHealth } from "../hooks/useHealth";

export function StatusPage() {
  const { live, ready } = useHealth();
  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="border-b border-slate-200 bg-white px-6 py-4">
        <h1 className="text-xl font-semibold">Warden</h1>
      </header>
      <Nav />
      <main className="mx-auto max-w-xl space-y-4 px-6 py-8">
        <p className="rounded border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          Foundation only. No authorization features are implemented yet. This is a development build.
        </p>
        <section aria-label="Backend health" className="space-y-2">
          <HealthBadge label="Backend live" state={live} />
          <HealthBadge label="Backend ready (database)" state={ready} />
        </section>
      </main>
    </div>
  );
}
