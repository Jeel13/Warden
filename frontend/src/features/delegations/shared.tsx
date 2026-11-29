import { agents, services } from "../../api/admin";
import { Mono, Pill } from "../../components/ui/primitives";
import { Table } from "../../components/ui/Table";
import { StatusPill } from "../../components/ui/status";
import { useResource } from "../../hooks/useResource";
import { dateTime, isPast, money, shortId } from "../../lib/format";
import { Link } from "../../lib/router";
import type { Budget } from "../../types/api";

export function useNames() {
  const a = useResource(() => agents.list(), []);
  const s = useResource(() => services.list(), []);
  return {
    agent: (id: string) => a.data?.find((x) => x.id === id)?.name ?? shortId(id),
    service: (id: string) => s.data?.find((x) => x.id === id)?.name ?? shortId(id),
  };
}

/** An active row past its expiry is shown as expired: expiry is evaluated on every request. */
export function EffectiveStatus({ status, expiresAt }: { status: string; expiresAt: string }) {
  return <StatusPill status={status === "active" && isPast(expiresAt) ? "expired" : status} />;
}

export function Constraints({ value }: { value: Record<string, string[]> }) {
  const entries = Object.entries(value);
  if (!entries.length) return <span className="text-zinc-500">none (operation scope only)</span>;
  return <>{entries.map(([k, v]) => <div key={k}><span className="text-zinc-400">{k}:</span> <Mono>{v.join(", ")}</Mono></div>)}</>;
}

export function Ops({ ops }: { ops: string[] }) {
  return <div className="flex flex-wrap gap-1">{ops.map((o) => <Pill key={o} tone="neutral"><span className="font-mono">{o}</span></Pill>)}</div>;
}

export function BudgetBar({ b }: { b: Budget }) {
  if (b.budget_cents === null) return <p className="text-sm text-zinc-500">No monetary budget is set, so budget-consuming operations are not available.</p>;
  const total = Math.max(b.budget_cents, 1);
  const parts: [string, number, string, string][] = [
    ["Consumed", b.consumed_cents, "bg-indigo-400", "executed and confirmed"],
    ["Reserved", b.reserved_cents, "bg-sky-400", "in flight"],
    ["Unknown", b.unknown_cents, "bg-amber-400", "retained: possibly executed, never released automatically"],
    ["Available", b.available_cents ?? 0, "bg-zinc-700", "can still be reserved"],
  ];
  return (
    <div className="space-y-3">
      <div className="flex h-3 overflow-hidden rounded-full bg-zinc-800" role="img" aria-label="Budget usage">
        {parts.map(([l, n, c]) => n > 0 && <div key={l} className={c} style={{ width: `${(n / total) * 100}%` }} />)}
      </div>
      <ul className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
        {parts.map(([l, n, c, hint]) => (
          <li key={l} className="rounded-md border border-zinc-800 px-3 py-2">
            <div className="flex items-center gap-1.5 text-xs text-zinc-400"><span className={`h-2 w-2 rounded-sm ${c}`} aria-hidden />{l}</div>
            <div className="tabular-nums text-zinc-100">{money(n)}</div>
            <div className="text-[11px] text-zinc-500">{hint}</div>
          </li>
        ))}
      </ul>
      <p className="text-xs text-zinc-500">Budget {money(b.budget_cents)} · used {money(b.used_cents)} (consumed, reserved and unknown together) · released amounts ({money(b.released_cents)}) were returned after a confirmed no-effect outcome.</p>
    </div>
  );
}

export function Reservations({ b }: { b: Budget }) {
  if (!b.reservations.length) return <p className="text-sm text-zinc-500">No reservations yet.</p>;
  const tone = { consumed: "info", reserved: "neutral", unknown: "warn", released: "muted" } as const;
  return (
    <Table label="Reservations" rows={b.reservations} rowKey={(r) => r.id} columns={[
      { header: "Amount", cell: (r) => <span className="tabular-nums">{money(r.amount_cents)}</span> },
      { header: "Status", cell: (r) => <Pill tone={tone[r.status]}>{r.status}</Pill> },
      { header: "Request", cell: (r) => <Link to={`/requests/${r.api_request_id}`} className="font-mono text-xs text-indigo-300 hover:underline">{shortId(r.api_request_id)}</Link> },
      { header: "Reserved", cell: (r) => <span className="text-zinc-400">{dateTime(r.created_at)}</span> },
      { header: "Settled", cell: (r) => <span className="text-zinc-400">{dateTime(r.settled_at)}</span> },
    ]} />
  );
}
