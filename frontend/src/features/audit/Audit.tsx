import type { ReactNode } from "react";
import { agents, audit, PAGE } from "../../api/admin";
import { Card, KeyValue, Mono, Notice, PageHeader, Pill, type Tone } from "../../components/ui/primitives";
import { Field, Input, JsonBlock, Select } from "../../components/ui/forms";
import { Async } from "../../components/ui/states";
import { Pagination, Table } from "../../components/ui/Table";
import { useResource } from "../../hooks/useResource";
import { dateTime, relative, shortId } from "../../lib/format";
import { Link, setQuery, useLocation } from "../../lib/router";
import type { AuditEvent } from "../../types/api";

const CATEGORIES = ["gateway", "approval", "budget", "agent", "credential", "policy", "registry", "delegation", "task", "consent", "customer", "auth", "admin"];
const OUTCOMES: [string, string][] = [["gateway.executed", "Executed (upstream answered)"], ["gateway.execution_failed", "Execution failed (not sent)"], ["gateway.execution_unknown", "Execution outcome unknown"]];

/** Decision events and execution events are different things: label them so. */
export function eventKind(type: string): [Tone, string] {
  if (type === "gateway.decision") return ["info", "authorization decision"];
  if (type === "gateway.request_rejected") return ["muted", "rejected before decision"];
  if (type === "gateway.executed") return ["good", "execution outcome"];
  if (type === "gateway.execution_failed") return ["bad", "execution outcome"];
  if (type === "gateway.execution_unknown") return ["warn", "execution outcome"];
  if (type.startsWith("approval.")) return ["warn", "approval"];
  if (type.startsWith("budget.")) return ["neutral", "budget"];
  return ["muted", type.split(".")[0]];
}

const TARGET_LINK: Record<string, (id: string) => string> = {
  api_request: (id) => `/requests/${id}`, approval: (id) => `/approvals/${id}`, delegation: (id) => `/delegations/${id}`,
  task_grant: (id) => `/task-grants/${id}`, agent: (id) => `/agents/${id}`, policy: (id) => `/policies/${id}`, service: (id) => `/services/${id}`,
};
const META_LINK: Record<string, (id: string) => string> = {
  api_request_id: (id) => `/requests/${id}`, execution_request_id: (id) => `/requests/${id}`, delegation_id: (id) => `/delegations/${id}`,
  task_grant_id: (id) => `/task-grants/${id}`, service_id: (id) => `/services/${id}`,
};

const toIso = (local: string | null) => (local ? new Date(local).toISOString() : null);
const toLocal = (iso: string | null) => {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};

export function AuditList() {
  const { query } = useLocation();
  const offset = Number(query.get("offset") ?? 0) || 0;
  const keys = ["category", "event_type", "actor_id", "operation_id", "decision", "since", "until", "target_id", "request_id"] as const;
  const f = Object.fromEntries(keys.map((k) => [k, query.get(k)]));
  const events = useResource(() => audit.list({ ...f, actor_type: f.actor_id ? "agent" : null, offset }), [query.toString()], 20000);
  const agentList = useResource(() => agents.list(), []);
  return (
    <>
      <PageHeader title="Audit logs" description="Append-only through the application interface. This log is not tamper-proof: the database role can still modify rows." />
      <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        <Field label="Category" htmlFor="a-cat">
          <Select id="a-cat" value={f.category ?? ""} onChange={(e) => setQuery({ category: e.target.value, event_type: null, offset: null })}>
            <option value="">Any</option>{CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
          </Select>
        </Field>
        <Field label="Execution outcome" htmlFor="a-outcome">
          <Select id="a-outcome" value={OUTCOMES.some(([t]) => t === f.event_type) ? f.event_type! : ""}
            onChange={(e) => setQuery({ event_type: e.target.value, category: null, offset: null })}>
            <option value="">Any event</option>{OUTCOMES.map(([t, l]) => <option key={t} value={t}>{l}</option>)}
          </Select>
        </Field>
        <Field label="Agent" htmlFor="a-agent">
          <Select id="a-agent" value={f.actor_id ?? ""} onChange={(e) => setQuery({ actor_id: e.target.value, offset: null })}>
            <option value="">Any actor</option>{agentList.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </Select>
        </Field>
        <Field label="Operation" htmlFor="a-op">
          <Input id="a-op" placeholder="orders.refund" defaultValue={f.operation_id ?? ""} key={`op-${f.operation_id}`}
            onKeyDown={(e) => e.key === "Enter" && setQuery({ operation_id: (e.target as HTMLInputElement).value.trim(), offset: null })}
            onBlur={(e) => e.target.value.trim() !== (f.operation_id ?? "") && setQuery({ operation_id: e.target.value.trim(), offset: null })} />
        </Field>
        <Field label="Decision" htmlFor="a-decision">
          <Select id="a-decision" value={f.decision ?? ""} onChange={(e) => setQuery({ decision: e.target.value, offset: null })}>
            <option value="">Any</option><option>ALLOW</option><option>DENY</option><option>REVIEW</option>
          </Select>
        </Field>
        <Field label="From" htmlFor="a-since"><Input id="a-since" type="datetime-local" value={toLocal(f.since)} onChange={(e) => setQuery({ since: toIso(e.target.value), offset: null })} /></Field>
        <Field label="Until" htmlFor="a-until"><Input id="a-until" type="datetime-local" value={toLocal(f.until)} onChange={(e) => setQuery({ until: toIso(e.target.value), offset: null })} /></Field>
      </div>
      {(f.target_id || f.request_id) && (
        <div className="mb-3 flex items-center gap-2 text-sm text-zinc-400">
          Filtered to {f.target_id ? <>target <Mono>{f.target_id}</Mono></> : <>request <Mono>{f.request_id}</Mono></>}
          <button type="button" className="text-indigo-300 hover:underline" onClick={() => setQuery({ target_id: null, request_id: null })}>clear</button>
        </div>
      )}
      <Async resource={events} empty={(rows) => (rows.length || offset ? null : <p className="rounded-lg border border-dashed border-zinc-800 py-10 text-center text-sm text-zinc-500">No audit events match.</p>)}>
        {(rows) => (
          <>
            <Table label="Audit events" rows={rows} rowKey={(e) => e.id} href={(e) => `/audit/${e.id}`} columns={[
              { header: "Time", cell: (e) => <span className="whitespace-nowrap text-zinc-400" title={dateTime(e.created_at)}>{relative(e.created_at)}</span> },
              { header: "Event", cell: (e) => { const [tone, kind] = eventKind(e.event_type); return <><Mono>{e.event_type}</Mono><div className="mt-0.5"><Pill tone={tone}>{kind}</Pill></div></>; } },
              { header: "Actor", cell: (e) => <>{e.actor.name ?? <span className="text-zinc-500">—</span>}<div className="text-xs text-zinc-500">{e.actor.type}</div></> },
              { header: "Target", cell: (e) => e.target_type ? <><span className="text-xs text-zinc-400">{e.target_type}</span> <Mono>{shortId(e.target_id)}</Mono></> : "—" },
              { header: "Summary", cell: (e) => <MetaSummary e={e} /> },
            ]} />
            <Pagination offset={offset} size={PAGE} count={rows.length} onChange={(o) => setQuery({ offset: o ? String(o) : null })} />
          </>
        )}
      </Async>
    </>
  );
}

function MetaSummary({ e }: { e: AuditEvent }) {
  const m = e.metadata;
  const parts = ["operation_id", "decision", "reason_code", "upstream_status", "amount_cents", "reason"].filter((k) => m[k] !== undefined && m[k] !== null);
  return <span className="font-mono text-[11px] text-zinc-400">{parts.map((k) => `${k}=${String(m[k])}`).join(" ") || "—"}</span>;
}

export function AuditDetail({ id }: { id: string }) {
  const event = useResource(() => audit.get(id), [id]);
  return (
    <Async resource={event}>
      {(e) => {
        const [tone, kind] = eventKind(e.event_type);
        const links = Object.entries(e.metadata).filter(([k, v]) => META_LINK[k] && typeof v === "string");
        return (
          <>
            <PageHeader back={{ to: "/audit", label: "Audit logs" }} title={<span className="flex items-center gap-2"><Mono className="text-base text-zinc-50">{e.event_type}</Mono><Pill tone={tone}>{kind}</Pill></span>}
              description={<>Event <Mono>{e.id}</Mono></>} />
            <div className="grid gap-6 lg:grid-cols-2">
              <Card title="Event">
                <KeyValue items={[
                  ["Recorded", dateTime(e.created_at)],
                  ["Actor", <>{e.actor.name ?? "—"} <span className="text-xs text-zinc-500">({e.actor.type}{e.actor.id ? ` ${shortId(e.actor.id)}` : ""})</span></>],
                  ["Target", e.target_type ? <>{e.target_type} {e.target_id && TARGET_LINK[e.target_type]
                    ? <Link to={TARGET_LINK[e.target_type](e.target_id)} className="font-mono text-xs text-indigo-300 hover:underline">{e.target_id}</Link>
                    : <Mono>{e.target_id ?? "—"}</Mono>}</> : "—"],
                  ["Request ID", e.request_id ? <Link to={`/audit?request_id=${e.request_id}`} className="font-mono text-xs text-indigo-300 hover:underline">{e.request_id}</Link> : "—"],
                  ...links.map(([k, v]) => [k, <Link to={META_LINK[k](v as string)} className="font-mono text-xs text-indigo-300 hover:underline">{String(v)}</Link>] as [string, ReactNode]),
                ]} />
                {e.event_type === "gateway.decision" && <div className="mt-3"><Notice tone="muted">An authorization decision. Whether anything executed is recorded by a separate execution event.</Notice></div>}
              </Card>
              <Card title="Metadata"><JsonBlock value={e.metadata} /></Card>
              <Card title="Details" className="lg:col-span-2">
                {e.details ? <JsonBlock value={e.details} /> : <p className="text-sm text-zinc-500">No structured details for this event.</p>}
                <p className="mt-2 text-xs text-zinc-500">Metadata and details are sanitized when written; secret-looking keys are also redacted when read.</p>
              </Card>
            </div>
          </>
        );
      }}
    </Async>
  );
}
