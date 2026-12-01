import type { ReactNode } from "react";
import { CheckCircle2, CircleDashed, CircleHelp, CircleMinus, Clock, XCircle } from "lucide-react";
import { agents, PAGE, requests } from "../../api/admin";
import { Card, KeyValue, Mono, Notice, PageHeader, Pill, type Tone } from "../../components/ui/primitives";
import { Field, Input, Select } from "../../components/ui/forms";
import { Async } from "../../components/ui/states";
import { Pagination, Table } from "../../components/ui/Table";
import { DecisionPill, ExecutionPill, StatusPill } from "../../components/ui/status";
import { useResource } from "../../hooks/useResource";
import { dateTime, money, relative, shortId } from "../../lib/format";
import { Link, setQuery, useLocation } from "../../lib/router";
import type { RequestDetail, StageStatus } from "../../types/api";

const FILTERS = ["agent_id", "operation_id", "decision", "execution_status", "origin", "since", "until"] as const;

const toIso = (local: string | null) => (local ? new Date(local).toISOString() : null);
const toLocal = (iso: string | null) => {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};

export function RequestList() {
  const { query } = useLocation();
  const offset = Number(query.get("offset") ?? 0) || 0;
  const filters = Object.fromEntries(FILTERS.map((k) => [k, query.get(k)]));
  const key = query.toString();
  const rows = useResource(() => requests.list({ ...filters, offset }), [key], 15000);
  const agentList = useResource(() => agents.list(), []);
  return (
    <>
      <PageHeader title="Gateway requests" description="Every authenticated gateway request, newest first. Select a row to inspect how it was authorized." />
      <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        <Field label="Agent" htmlFor="f-agent">
          <Select id="f-agent" value={filters.agent_id ?? ""} onChange={(e) => setQuery({ agent_id: e.target.value, offset: null })}>
            <option value="">Any</option>
            {agentList.data?.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </Select>
        </Field>
        <Field label="Operation" htmlFor="f-op">
          <Input id="f-op" placeholder="orders.refund" defaultValue={filters.operation_id ?? ""} key={`op-${filters.operation_id}`}
            onKeyDown={(e) => e.key === "Enter" && setQuery({ operation_id: (e.target as HTMLInputElement).value.trim(), offset: null })}
            onBlur={(e) => e.target.value.trim() !== (filters.operation_id ?? "") && setQuery({ operation_id: e.target.value.trim(), offset: null })} />
        </Field>
        <Field label="Decision" htmlFor="f-decision">
          <Select id="f-decision" value={filters.decision ?? ""} onChange={(e) => setQuery({ decision: e.target.value, offset: null })}>
            <option value="">Any</option><option value="ALLOW">ALLOW</option><option value="DENY">DENY</option>
            <option value="REVIEW">REVIEW</option><option value="none">Rejected (no decision)</option>
          </Select>
        </Field>
        <Field label="Execution" htmlFor="f-exec">
          <Select id="f-exec" value={filters.execution_status ?? ""} onChange={(e) => setQuery({ execution_status: e.target.value, offset: null })}>
            <option value="">Any</option><option value="not_dispatched">Not dispatched</option><option value="confirmed_response">Responded</option>
            <option value="failed_pre_dispatch">Not sent</option><option value="unknown">Unknown outcome</option><option value="dispatching">Dispatching</option>
          </Select>
        </Field>
        <Field label="Origin" htmlFor="f-origin">
          <Select id="f-origin" value={filters.origin ?? ""} onChange={(e) => setQuery({ origin: e.target.value, offset: null })}>
            <option value="">Any</option><option value="agent">Agent submission</option><option value="approval_execution">Approval execution</option>
          </Select>
        </Field>
        <Field label="From" htmlFor="f-since">
          <Input id="f-since" type="datetime-local" value={toLocal(filters.since)} onChange={(e) => setQuery({ since: toIso(e.target.value), offset: null })} />
        </Field>
        <Field label="Until" htmlFor="f-until">
          <Input id="f-until" type="datetime-local" value={toLocal(filters.until)} onChange={(e) => setQuery({ until: toIso(e.target.value), offset: null })} />
        </Field>
      </div>
      <Async resource={rows} empty={(r) => (r.length || offset ? null : <EmptyRequests filtered={FILTERS.some((k) => filters[k])} />)}>
        {(r) => (
          <>
            <Table label="Gateway requests" rows={r} rowKey={(x) => x.id} href={(x) => `/requests/${x.id}`} columns={[
              { header: "Time", cell: (x) => <span className="whitespace-nowrap text-zinc-400" title={dateTime(x.created_at)}>{relative(x.created_at)}</span> },
              { header: "Agent", cell: (x) => <><div>{x.agent.name}</div><div className="text-xs text-zinc-500">{x.credential.purpose} credential</div></> },
              { header: "Operation", cell: (x) => <><Mono>{x.operation_id ?? "—"}</Mono><div className="text-xs text-zinc-500">{x.method}{x.service ? ` · ${x.service.slug}` : ""}</div></> },
              { header: "Decision", cell: (x) => <><DecisionPill decision={x.decision} /><div className="mt-0.5 font-mono text-[11px] text-zinc-500">{x.reason_code}</div></> },
              { header: "Execution", cell: (x) => <ExecutionPill status={x.execution_status} upstream={x.upstream_status} /> },
              { header: "Origin", cell: (x) => x.origin === "approval_execution" ? <Pill tone="info">approval execution</Pill> : <span className="text-xs text-zinc-500">agent</span> },
              { header: "Latency", className: "text-right", cell: (x) => <span className="tabular-nums text-zinc-400">{x.latency_ms != null ? `${x.latency_ms} ms` : "—"}</span> },
            ]} />
            <Pagination offset={offset} size={PAGE} count={r.length} onChange={(o) => setQuery({ offset: o ? String(o) : null })} />
          </>
        )}
      </Async>
    </>
  );
}

function EmptyRequests({ filtered }: { filtered: boolean }) {
  return (
    <div className="rounded-lg border border-dashed border-zinc-800 py-10 text-center text-sm text-zinc-500">
      {filtered ? "No requests match these filters." : "No gateway requests have been recorded yet. Run the scripted agents to generate traffic."}
    </div>
  );
}

const STAGE_LABEL: Record<string, string> = {
  authentication: "Authentication", organization: "Organization scope", resolution: "Service and endpoint resolution",
  validation: "Request validation", delegation: "Delegation", entitlement: "Customer entitlements", resource: "Resource context and ownership",
  task: "Task restrictions", policy: "Policy evaluation", budget: "Budget eligibility and reservation", approval: "Human approval",
  dispatch: "Dispatch and execution",
};
const STAGE_STYLE: Record<StageStatus, [Tone, typeof CheckCircle2, string]> = {
  passed: ["good", CheckCircle2, "passed"], failed: ["bad", XCircle, "failed"], review: ["warn", Clock, "review required"],
  pending: ["warn", Clock, "pending"], not_applicable: ["muted", CircleMinus, "not applicable"], unknown: ["muted", CircleHelp, "unknown"],
  not_reached: ["muted", CircleDashed, "not reached"],
};
const ICON_COLOR: Record<Tone, string> = { good: "text-emerald-400", bad: "text-rose-400", warn: "text-amber-400", muted: "text-zinc-600", neutral: "text-zinc-300", info: "text-indigo-300" };

function Stages({ detail }: { detail: RequestDetail }) {
  if (!detail.trace.available) {
    return (
      <Notice tone="muted">
        No authorization trace was recorded for this request. It was recorded before tracing existed (Specification 08). Only the stored
        decision, reason and execution status below are known; no individual check is shown as passed.
      </Notice>
    );
  }
  return (
    <ol className="relative space-y-0" aria-label="Authorization stages">
      {detail.trace.stages.map((s, i) => {
        const [tone, Icon, label] = STAGE_STYLE[s.status];
        const dispatchUnknown = s.stage === "dispatch" && s.status === "unknown";
        return (
          <li key={s.stage} className="flex items-start gap-3 py-1.5">
            <div className="flex flex-col items-center">
              <Icon className={`h-4 w-4 ${ICON_COLOR[tone]}`} aria-hidden />
              {i < detail.trace.stages.length - 1 && <span className="mt-1 h-4 w-px bg-zinc-800" aria-hidden />}
            </div>
            <div className="flex flex-1 flex-wrap items-center justify-between gap-2">
              <span className={`text-sm ${tone === "muted" ? "text-zinc-500" : "text-zinc-200"}`}>{STAGE_LABEL[s.stage] ?? s.stage}</span>
              <Pill tone={tone}>{dispatchUnknown ? "possibly executed" : label}</Pill>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

const DISPATCH: Record<string, [Tone, string]> = {
  no: ["muted", "No. Nothing was sent to the protected business operation."],
  not_sent: ["bad", "Attempted, but provably not sent (connection failed before sending)."],
  sent: ["good", "Yes. The upstream service received the request and answered."],
  possibly: ["warn", "Possibly. Sending began and no outcome was recorded; it may have executed. Warden does not retry it."],
};

export function RequestInspector({ id }: { id: string }) {
  const detail = useResource(() => requests.get(id), [id]);
  return (
    <Async resource={detail}>
      {(d) => (
        <>
          <PageHeader back={{ to: "/requests", label: "Requests" }}
            title={<span className="flex flex-wrap items-center gap-2"><Mono className="text-base text-zinc-50">{d.operation_id ?? `${d.method} (unresolved)`}</Mono><DecisionPill decision={d.decision} /></span>}
            description={<>Request <Mono>{d.id}</Mono> · {dateTime(d.created_at)}</>} />
          <InspectorBody d={d} />
        </>
      )}
    </Async>
  );
}

/** A link in the administrator dashboard; plain text where the viewer has no access to the linked page. */
function Ref({ linked, to, className, children }: { linked: boolean; to: string; className?: string; children: ReactNode }) {
  return linked ? <Link to={to} className={className}>{children}</Link> : <span className="text-zinc-200">{children}</span>;
}

/** The request inspector body. Also used by the hosted playground (`linked={false}`), which has no dashboard pages. */
export function InspectorBody({ d, linked = true, approverLabel = "an administrator" }: { d: RequestDetail; linked?: boolean; approverLabel?: string }) {
  return (
    <>
      {d.origin === "approval_execution" && (
        <div className="mb-4"><Notice tone="info">This record is the execution of an approved request, created when {approverLabel} approved it. It is not a new agent submission.</Notice></div>
      )}
      <div className="grid gap-6 lg:grid-cols-5">
        <div className="space-y-6 lg:col-span-3">
          <Card title="Decision">
            <KeyValue items={[
              ["Decision", <DecisionPill decision={d.decision} />],
              ["Reason code", <Mono>{d.reason_code ?? "—"}</Mono>],
              ...(d.external_reason_code && d.external_reason_code !== d.reason_code
                ? [["Shown to the agent", <><Mono>{d.external_reason_code}</Mono> <span className="text-xs text-zinc-500">(existence is not revealed)</span></>] as [string, ReactNode]] : []),
              ["Explanation", d.explanation ?? (d.reason_code === "review_approved" ? `Review was required and ${approverLabel} approved this execution; every other check was re-run first.`
                : d.decision === null ? "Rejected before an authorization decision." : "—")],
              ["Error returned", d.error_code ? <Mono>{d.error_code}</Mono> : "—"],
            ]} />
          </Card>
          <Card title="Authorization stages">
            <Stages detail={d} />
            {d.trace.available && <p className="mt-3 text-xs text-zinc-500">Stages are recorded only where the pipeline reached them. Unknown means no evidence was recorded; it is never shown as passed.</p>}
          </Card>
          <Card title="Policy evidence">
            {d.evidence.length === 0 ? <p className="text-sm text-zinc-500">No policy rule matched (or evaluation did not run).</p> : (
              <Table label="Matched rules" rows={d.evidence} rowKey={(e) => `${e.policy_id}:${e.rule_id}`} columns={[
                { header: "Policy", cell: (e) => <Ref linked={linked} to={`/policies/${e.policy_id}`} className="text-indigo-300 hover:underline">{e.policy_name ?? shortId(e.policy_id)}</Ref> },
                { header: "Version", cell: (e) => <span className="tabular-nums">v{e.policy_version}</span> },
                { header: "Rule", cell: (e) => <Mono>{e.rule_id}</Mono> },
                { header: "Effect", cell: (e) => <Pill tone={e.effect === "allow" ? "good" : e.effect === "deny" ? "bad" : "warn"}>{e.effect}</Pill> },
              ]} />
            )}
          </Card>
          <Card title="Related audit events">
            {d.audit_events.length === 0 ? <p className="text-sm text-zinc-500">None.</p> : (
              <ul className="divide-y divide-zinc-800 text-sm">
                {d.audit_events.map((e) => (
                  <li key={e.id} className="flex items-center justify-between gap-2 py-1.5">
                    <Ref linked={linked} to={`/audit/${e.id}`} className="font-mono text-xs text-indigo-300 hover:underline">{e.event_type}</Ref>
                    <span className="text-xs text-zinc-500">{dateTime(e.created_at)}</span>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
        <div className="space-y-6 lg:col-span-2">
          <Card title="Identity">
            <KeyValue items={[
              ["Agent", <Ref linked={linked} to={`/agents/${d.agent.id}`} className="text-indigo-300 hover:underline">{d.agent.name}</Ref>],
              ["Agent type", d.agent.agent_type],
              ["Credential", <><Mono>{shortId(d.credential.id)}</Mono> <span className="text-xs text-zinc-500">({d.credential.purpose})</span></>],
              ["Service", d.service ? <Ref linked={linked} to={`/services/${d.service.id}`} className="text-indigo-300 hover:underline">{d.service.name}</Ref> : "Not resolved"],
              ["Method", <Mono>{d.method}</Mono>],
              ["Origin", d.origin === "agent" ? "Agent submission" : "Approval execution"],
            ]} />
          </Card>
          <Card title="Authority">
            <KeyValue items={[
              ["Delegation", d.delegation ? <><Ref linked={linked} to={`/delegations/${d.delegation.id}`} className="text-indigo-300 hover:underline">{shortId(d.delegation.id)}</Ref> <StatusPill status={d.delegation.status} /></> : "Not applicable"],
              ["Customer", d.delegation?.customer_reference ? <Mono>{d.delegation.customer_reference}</Mono> : "—"],
              ["Task", d.task ? <><Ref linked={linked} to={`/task-grants/${d.task.id}`} className="text-indigo-300 hover:underline">{shortId(d.task.id)}</Ref> <StatusPill status={d.task.status} /></> : "Not applicable"],
              ["Approval", d.approval ? <><Ref linked={linked} to={`/approvals/${d.approval.id}`} className="text-indigo-300 hover:underline">{shortId(d.approval.id)}</Ref> <StatusPill status={d.approval.status} /> <span className="text-xs text-zinc-500">{d.approval.role === "original" ? "created by this request" : "executed by this record"}</span></> : "None"],
              ["Reservation", d.reservation ? <>{money(d.reservation.amount_cents)} <StatusPill status={d.reservation.status} /></> : "None"],
            ]} />
          </Card>
          <Card title="Execution">
            <div className="mb-3"><Notice tone={DISPATCH[d.dispatch][0]}>{DISPATCH[d.dispatch][1]}</Notice></div>
            <KeyValue items={[
              ["Execution status", <ExecutionPill status={d.execution_status} upstream={d.upstream_status} />],
              ["Upstream status", d.upstream_status ?? "—"],
              ["Latency", d.latency_ms != null ? `${d.latency_ms} ms` : "—"],
              ["Completed", dateTime(d.completed_at)],
            ]} />
          </Card>
        </div>
      </div>
    </>
  );
}
