// Placeholders for later specifications. They are intentionally not links.
const ITEMS = ["Services", "Agents", "Approvals", "Audit"];

export function Nav() {
  return (
    <nav aria-label="Planned sections" className="flex gap-4 border-b border-slate-200 bg-white px-6 py-3">
      {ITEMS.map((item) => (
        <span key={item} aria-disabled="true" className="cursor-not-allowed text-sm text-slate-400">
          {item} <span className="text-xs">(unavailable)</span>
        </span>
      ))}
    </nav>
  );
}
