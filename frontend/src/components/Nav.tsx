export type Section = "status" | "approvals";

// Only Approvals is built; the others are placeholders for later specifications and are not links.
const PLANNED = ["Services", "Agents", "Audit"];

export function Nav({ current, onSelect, pending }: { current: Section; onSelect: (s: Section) => void; pending: number | null }) {
  const tab = (section: Section, label: string) => (
    <button
      type="button"
      onClick={() => onSelect(section)}
      aria-current={current === section ? "page" : undefined}
      className={`text-sm ${current === section ? "font-semibold text-slate-900" : "text-slate-600 hover:text-slate-900"}`}
    >
      {label}
    </button>
  );
  return (
    <nav aria-label="Sections" className="flex gap-4 border-b border-slate-200 bg-white px-6 py-3">
      {tab("status", "Status")}
      {tab("approvals", pending ? `Approvals (${pending >= 100 ? "100+" : pending})` : "Approvals")}
      {PLANNED.map((item) => (
        <span key={item} aria-disabled="true" className="cursor-not-allowed text-sm text-slate-400">
          {item} <span className="text-xs">(unavailable)</span>
        </span>
      ))}
    </nav>
  );
}
