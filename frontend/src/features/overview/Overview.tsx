import { AlertTriangle } from "lucide-react";
import { approvals, dashboard, requests } from "../../api/admin";
import { Card, Notice, PageHeader, Pill, Stat } from "../../components/ui/primitives";
import { Async } from "../../components/ui/states";
import { Table } from "../../components/ui/Table";
import { DecisionPill, ExecutionPill } from "../../components/ui/status";
import { useResource } from "../../hooks/useResource";
import { money, relative } from "../../lib/format";
import { Link, setQuery, useLocation } from "../../lib/router";
import type { Activity, Bucket, Summary } from "../../types/api";

const WINDOWS = [["24h", "Last 24 hours"], ["7d", "Last 7 days"], ["30d", "Last 30 days"]] as const;
const SERIES: [keyof Omit<Bucket, "start">, string, string][] = [
  ["allow", "Allowed", "fill-emerald-500"], ["review", "Review required", "fill-amber-400"],
  ["deny", "Denied", "fill-rose-500"], ["rejected", "Rejected before a decision", "fill-zinc-500"],
];

export function Overview() {
  const { query } = useLocation();
  const window = WINDOWS.some(([w]) => w === query.get("window")) ? query.get("window")! : "24h";
  const summary = useResource(() => dashboard.summary(window), [window], 15000);
  const activity = useResource(() => dashboard.activity(window), [window], 15000);
  const recent = useResource(() => requests.list({ origin: "agent", limit: 10 }), [], 15000);
  const pending = useResource(() => approvals.list("pending"), [], 15000);
  return (
    <>
      <PageHeader title="Overview" description="Live counts from this organization's records. Original requests are agent submissions; approval executions are counted separately."
        actions={
          <div role="group" aria-label="Time window" className="flex rounded-md border border-zinc-800 p-0.5">
            {WINDOWS.map(([w, label]) => (
              <button key={w} type="button" onClick={() => setQuery({ window: w === "24h" ? null : w })} aria-pressed={w === window}
                className={`rounded px-2.5 py-1 text-xs ${w === window ? "bg-zinc-800 text-zinc-50" : "text-zinc-400 hover:text-zinc-200"}`}>{label}</button>
            ))}
          </div>
        } />
      <Async resource={summary}>{(s) => <SummaryGrid s={s} />}</Async>
      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Card title="Authorization activity" className="lg:col-span-2">
          <Async resource={activity}>{(a) => <ActivityChart activity={a} />}</Async>
        </Card>
        <Card title="Decision distribution">
          <Async resource={summary}>{(s) => <Distribution s={s} />}</Async>
        </Card>
      </div>
      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Card title="Recent gateway activity" className="lg:col-span-2" actions={<Link to="/requests" className="text-xs text-indigo-300 hover:underline">All requests</Link>}>
          <Async resource={recent} empty={(rows) => (rows.length ? null : <p className="text-sm text-zinc-500">No gateway requests recorded yet.</p>)}>
            {(rows) => (
              <Table label="Recent gateway requests" rows={rows} rowKey={(r) => r.id} href={(r) => `/requests/${r.id}`} columns={[
                { header: "When", cell: (r) => <span className="text-zinc-400">{relative(r.created_at)}</span> },
                { header: "Agent", cell: (r) => r.agent.name },
                { header: "Operation", cell: (r) => <span className="font-mono text-xs">{r.operation_id ?? `${r.method} (unresolved)`}</span> },
                { header: "Decision", cell: (r) => <DecisionPill decision={r.decision} /> },
                { header: "Execution", cell: (r) => <ExecutionPill status={r.execution_status} upstream={r.upstream_status} /> },
              ]} />
            )}
          </Async>
        </Card>
        <Card title="Pending approvals" actions={<Link to="/approvals" className="text-xs text-indigo-300 hover:underline">Approvals</Link>}>
          <Async resource={pending} empty={(rows) => (rows.length ? null : <p className="text-sm text-zinc-500">Nothing is waiting for review.</p>)}>
            {(rows) => (
              <ul className="divide-y divide-zinc-800">
                {rows.slice(0, 6).map((a) => (
                  <li key={a.id} className="py-2">
                    <Link to={`/approvals/${a.id}`} className="flex items-center justify-between gap-2 text-sm hover:text-zinc-50">
                      <span className="min-w-0">
                        <span className="font-mono text-xs">{a.operation_id}</span>
                        <span className="block truncate text-xs text-zinc-500">{a.agent.name} · expires {relative(a.expires_at)}</span>
                      </span>
                      {typeof a.body?.amount_cents === "number" && <span className="text-sm tabular-nums">{money(a.body.amount_cents as number, String(a.body.currency ?? "USD"))}</span>}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </Async>
        </Card>
      </div>
    </>
  );
}

function SummaryGrid({ s }: { s: Summary }) {
  const uncertain = s.outcomes.unknown + s.outcomes.unrecorded;
  return (
    <div className="space-y-3">
      {uncertain > 0 && (
        <Notice tone="warn">
          <span className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4" aria-hidden />
            {s.outcomes.unknown} request{s.outcomes.unknown === 1 ? "" : "s"} with an unknown execution outcome
            {s.outcomes.unrecorded > 0 && <> and {s.outcomes.unrecorded} with an unrecorded outcome</>}. They may have executed; Warden never retries them.
            <Link to="/requests?execution_status=unknown" className="ml-auto text-amber-200 underline">Review</Link>
          </span>
        </Notice>
      )}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <Stat label="Original requests" value={s.requests.total} hint={`since ${new Date(s.since).toLocaleString()}`} to="/requests?origin=agent" />
        <Stat label="Allowed" value={s.requests.allow} tone="good" to="/requests?decision=ALLOW&origin=agent" />
        <Stat label="Denied" value={s.requests.deny} tone="bad" to="/requests?decision=DENY&origin=agent" />
        <Stat label="Review required" value={s.requests.review} tone="warn" to="/requests?decision=REVIEW&origin=agent" />
        <Stat label="Rejected" value={s.requests.rejected} tone="muted" hint="ended before a decision" to="/requests?decision=none&origin=agent" />
        <Stat label="Approval executions" value={s.approval_executions.total} tone="info" hint="not counted as submissions" to="/requests?origin=approval_execution" />
        <Stat label="Pending approvals" value={s.approvals.pending} tone={s.approvals.pending ? "warn" : "neutral"} to="/approvals" />
        <Stat label="Unknown outcomes" value={s.outcomes.unknown} tone={s.outcomes.unknown ? "warn" : "neutral"} hint="current, all time" to="/requests?execution_status=unknown" />
        <Stat label="Active agents" value={s.agents.active} hint={`${s.agents.total} registered`} to="/agents" />
        <Stat label="Services" value={s.services.registered} hint={`${s.services.enabled} enabled`} to="/services" />
        <Stat label="Active delegations" value={s.delegations.active} to="/delegations" />
        <Stat label="Active tasks" value={s.tasks.active} to="/task-grants" />
      </div>
    </div>
  );
}

function Distribution({ s }: { s: Summary }) {
  const total = s.requests.total;
  if (total === 0) return <p className="text-sm text-zinc-500">No original requests in this window.</p>;
  const rows: [string, number, string][] = [
    ["Allowed", s.requests.allow, "bg-emerald-500"], ["Review required", s.requests.review, "bg-amber-400"],
    ["Denied", s.requests.deny, "bg-rose-500"], ["Rejected", s.requests.rejected, "bg-zinc-500"],
  ];
  return (
    <div className="space-y-3">
      <div className="flex h-3 overflow-hidden rounded-full bg-zinc-800" role="img" aria-label="Decision distribution">
        {rows.map(([label, n, color]) => n > 0 && <div key={label} className={color} style={{ width: `${(n / total) * 100}%` }} />)}
      </div>
      <ul className="space-y-1.5 text-sm">
        {rows.map(([label, n, color]) => (
          <li key={label} className="flex items-center gap-2">
            <span className={`h-2.5 w-2.5 rounded-sm ${color}`} aria-hidden />
            <span className="flex-1 text-zinc-300">{label}</span>
            <span className="tabular-nums text-zinc-100">{n}</span>
            <span className="w-12 text-right tabular-nums text-zinc-500">{Math.round((n / total) * 100)}%</span>
          </li>
        ))}
      </ul>
      <p className="text-xs text-zinc-500">Shares of {total} original requests in the window. REVIEW counts the request, not its later approval.</p>
    </div>
  );
}

function ActivityChart({ activity }: { activity: Activity }) {
  const { buckets } = activity;
  const totals = buckets.map((b) => b.allow + b.deny + b.review + b.rejected);
  const max = Math.max(...totals, 0);
  if (max === 0) return <p className="py-8 text-center text-sm text-zinc-500">No original requests in this window.</p>;
  const W = 720, H = 180, pad = 24, bw = (W - pad) / buckets.length;
  const label = (iso: string) => {
    const d = new Date(iso);
    return activity.bucket === "hour" ? d.toLocaleTimeString(undefined, { hour: "2-digit" }) : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  };
  const every = Math.ceil(buckets.length / 8);
  return (
    <div>
      <svg viewBox={`0 0 ${W} ${H + 20}`} className="w-full" role="img" aria-label={`Requests per ${activity.bucket}, maximum ${max}`}>
        <text x={0} y={10} className="fill-zinc-500 text-[10px]">{max}</text>
        <line x1={pad} x2={W} y1={H} y2={H} className="stroke-zinc-800" />
        {buckets.map((b, i) => {
          let y = H;
          return (
            <g key={b.start}>
              <title>{`${label(b.start)}: ${b.allow} allowed, ${b.review} review, ${b.deny} denied, ${b.rejected} rejected`}</title>
              {SERIES.map(([key, , cls]) => {
                const h = (b[key] / max) * (H - 14);
                y -= h;
                return h > 0 ? <rect key={key} x={pad + i * bw + 1} y={y} width={Math.max(1, bw - 2)} height={h} className={cls} /> : null;
              })}
              {i % every === 0 && <text x={pad + i * bw} y={H + 14} className="fill-zinc-500 text-[10px]">{label(b.start)}</text>}
            </g>
          );
        })}
      </svg>
      <div className="mt-2 flex flex-wrap gap-3 text-xs text-zinc-400">
        {SERIES.map(([key, name, cls]) => (
          <span key={key} className="flex items-center gap-1.5"><svg className="h-2.5 w-2.5" aria-hidden><rect width="10" height="10" className={cls} /></svg>{name}</span>
        ))}
        <Pill tone="muted">per {activity.bucket}, UTC-aligned</Pill>
      </div>
    </div>
  );
}
