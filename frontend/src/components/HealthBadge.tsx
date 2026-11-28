import type { HealthState } from "../types/health";

const STYLES: Record<HealthState, string> = {
  checking: "bg-slate-100 text-slate-600",
  ok: "bg-emerald-100 text-emerald-800",
  unavailable: "bg-red-100 text-red-800",
};
const LABELS: Record<HealthState, string> = {
  checking: "Checking",
  ok: "OK",
  unavailable: "Unavailable",
};

export function HealthBadge({ label, state }: { label: string; state: HealthState }) {
  return (
    <div className="flex items-center justify-between rounded border border-slate-200 bg-white px-4 py-3">
      <span className="text-sm font-medium text-slate-700">{label}</span>
      <span className={`rounded px-2 py-1 text-xs font-semibold ${STYLES[state]}`}>{LABELS[state]}</span>
    </div>
  );
}
