import { useRef, useState } from "react";
import { approvals, delegations, PAGE } from "../../api/admin";
import { ApiError } from "../../api/client";
import { Button, Card, KeyValue, Mono, Notice, PageHeader, Pill, type Tone } from "../../components/ui/primitives";
import { Field, JsonBlock, Select, TextArea } from "../../components/ui/forms";
import { Async } from "../../components/ui/states";
import { Pagination, Table } from "../../components/ui/Table";
import { useResource } from "../../hooks/useResource";
import { dateTime, money, relative, shortId } from "../../lib/format";
import { Link, setQuery, useLocation } from "../../lib/router";
import { useAdmin } from "../../lib/session";
import { APPROVAL_STATUSES, type Approval, type ApprovalStatus } from "../../types/approvals";

export const APPROVAL_STATE: Record<ApprovalStatus, [Tone, string, string]> = {
  pending: ["warn", "Pending review", "Waiting for an administrator. Nothing has been reserved or sent."],
  executing: ["info", "Approved, executing", "Approved and claimed. The execution is in flight or its outcome could not be recorded; it may have run."],
  executed: ["good", "Executed", "Approved and executed once. The upstream service confirmed success."],
  rejected: ["muted", "Rejected", "An administrator rejected it. It was never executed."],
  expired: ["muted", "Expired", "Not decided in time. It was never executed."],
  invalidated: ["bad", "Invalidated", "Revalidation at approval time failed, so it was not executed."],
  failed: ["bad", "Failed (no effect)", "Executed, and the upstream service confirmed it had no effect. Any reservation was released."],
  unknown: ["warn", "Outcome unknown", "Sending began and no outcome arrived. It may have executed. It is not a failure and must not be retried blindly."],
};

export function ApprovalStatusPill({ status }: { status: ApprovalStatus }) {
  const [tone, label, title] = APPROVAL_STATE[status];
  return <Pill tone={tone} title={title}>{label}</Pill>;
}

const amount = (a: Approval) => (typeof a.body?.amount_cents === "number" ? money(a.body.amount_cents as number, String(a.body.currency ?? "USD")) : null);

export function ApprovalList() {
  const { query } = useLocation();
  const raw = query.get("status");
  const status: ApprovalStatus | null = raw === "all" ? null : APPROVAL_STATUSES.includes(raw as ApprovalStatus) ? (raw as ApprovalStatus) : "pending";
  const offset = Number(query.get("offset") ?? 0) || 0;
  const list = useResource(() => approvals.list(status, offset), [status, offset], 10000);
  const count = useResource(() => approvals.pendingCount(), [], 10000);
  return (
    <>
      <PageHeader title="Approvals" description="Requests that matched a review rule. Approving re-runs every check against current state and executes the stored request at most once."
        actions={<span className="text-sm text-zinc-400">Pending: <strong className="text-amber-300">{count.data === null ? "…" : count.data >= 100 ? "100+" : count.data}</strong></span>} />
      <div className="mb-4 max-w-xs">
        <Field label="Status" htmlFor="ap-status">
          <Select id="ap-status" value={status ?? "all"} onChange={(e) => setQuery({ status: e.target.value === "pending" ? null : e.target.value, offset: null })}>
            <option value="all">All</option>
            {APPROVAL_STATUSES.map((s) => <option key={s} value={s}>{APPROVAL_STATE[s][1]}</option>)}
          </Select>
        </Field>
      </div>
      <Async resource={list} empty={(rows) => (rows.length || offset ? null : <p className="rounded-lg border border-dashed border-zinc-800 py-10 text-center text-sm text-zinc-500">{status === "pending" ? "Nothing is waiting for review." : "No approvals match."}</p>)}>
        {(rows) => (
          <>
            <Table label="Approvals" rows={rows} rowKey={(a) => a.id} href={(a) => `/approvals/${a.id}`} columns={[
              { header: "Created", cell: (a) => <span className="text-zinc-400" title={dateTime(a.created_at)}>{relative(a.created_at)}</span> },
              { header: "Operation", cell: (a) => <><Mono>{a.operation_id}</Mono><div className="text-xs text-zinc-500">{a.method} · {a.service.slug}</div></> },
              { header: "Agent", cell: (a) => a.agent.name },
              { header: "Amount", cell: (a) => <span className="tabular-nums">{amount(a) ?? "—"}</span> },
              { header: "Status", cell: (a) => <><ApprovalStatusPill status={a.status} />{a.status_reason && a.status !== "executed" && <div className="mt-0.5 font-mono text-[11px] text-zinc-500">{a.status_reason}</div>}</> },
              { header: "Expires", cell: (a) => <span className="text-zinc-400">{a.status === "pending" ? relative(a.expires_at) : "—"}</span> },
            ]} />
            <Pagination offset={offset} size={PAGE} count={rows.length} onChange={(o) => setQuery({ offset: o ? String(o) : null })} />
          </>
        )}
      </Async>
    </>
  );
}

export function ApprovalDetail({ id }: { id: string }) {
  const approval = useResource(() => approvals.get(id), [id]);
  return <Async resource={approval}>{(a) => <ApprovalView a={a} onChanged={approval.reload} />}</Async>;
}

function ApprovalView({ a, onChanged }: { a: Approval; onChanged: () => void }) {
  const { csrf_token } = useAdmin();
  const customer = useResource(async () => (a.delegation_id ? (await delegations.get(a.delegation_id)).subject : null), [a.delegation_id]);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submitting = useRef(false); // synchronous guard: a double click submits once
  const decide = async (approve: boolean) => {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError(null);
    try {
      await approvals.decide(a.id, approve, csrf_token, note);
    } catch (e) {
      if (e instanceof ApiError && e.code === "invalid_transition") setError("This approval was already decided or is no longer pending.");
      else if (e instanceof ApiError && e.status === 500) setError("The execution outcome could not be recorded. Treat it as possibly executed.");
      else if (e instanceof ApiError) setError(`The decision failed (${e.code}).`);
      else setError("Warden is unreachable. Reload to see the current state before trying again.");
    } finally {
      submitting.current = false;
      setBusy(false);
      onChanged();
      window.dispatchEvent(new Event("warden:approvals-changed"));
    }
  };
  const [tone, label, description] = APPROVAL_STATE[a.status];
  return (
    <>
      <PageHeader back={{ to: "/approvals", label: "Approvals" }}
        title={<span className="flex flex-wrap items-center gap-2"><Mono className="text-base text-zinc-50">{a.operation_id}</Mono><ApprovalStatusPill status={a.status} /></span>}
        description={<>Approval <Mono>{a.id}</Mono></>} />
      <div className="mb-4"><Notice tone={tone}><strong>{label}.</strong> {description}{a.status_reason && <> Reason: <Mono>{a.status_reason}</Mono>.</>}</Notice></div>
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <Card title="Requested operation">
            {amount(a) && <p className="mb-3 text-2xl font-semibold tabular-nums text-zinc-50" aria-label="Refund amount">{amount(a)}</p>}
            <KeyValue items={[
              ["Operation", <Mono>{a.operation_id}</Mono>], ["Method", <Mono>{a.method}</Mono>],
              ["Service", <Link to={`/services/${a.service.id}`} className="text-indigo-300 hover:underline">{a.service.name}</Link>],
              ["Path parameters", <Mono>{Object.entries(a.path_params).map(([k, v]) => `${k}=${v}`).join(" ") || "none"}</Mono>],
              ["Agent", <Link to={`/agents/${a.agent.id}`} className="text-indigo-300 hover:underline">{a.agent.name}</Link>],
              ["Customer", a.delegation_id ? <Mono>{customer.data ?? "…"}</Mono> : "Not applicable (independent agent)"],
              ["Delegation", a.delegation_id ? <Link to={`/delegations/${a.delegation_id}`} className="font-mono text-xs text-indigo-300 hover:underline">{shortId(a.delegation_id)}</Link> : "—"],
              ["Task", a.task_grant_id ? <Link to={`/task-grants/${a.task_grant_id}`} className="font-mono text-xs text-indigo-300 hover:underline">{shortId(a.task_grant_id)}</Link> : "—"],
            ]} />
            <div className="mt-3"><JsonBlock value={a.body ?? {}} /></div>
          </Card>
          <Card title="Why review is required">
            <ul className="space-y-1 text-sm">
              {a.review_requirements.map((r) => (
                <li key={`${r.policy_id}:${r.rule_id}`}>
                  Rule <Mono>{r.rule_id}</Mono> of <Link to={`/policies/${r.policy_id}`} className="text-indigo-300 hover:underline">policy {shortId(r.policy_id)}</Link> (v{r.policy_version})
                </li>
              ))}
            </ul>
            <p className="mt-2 text-xs text-zinc-500">Review never grants access by itself: an allow rule matched and no deny rule did.</p>
          </Card>
        </div>
        <div className="space-y-6">
          {a.status === "pending" && (
            <Card title="Decision">
              <div className="space-y-3">
                <Notice tone="info">This is a snapshot from when the agent asked. On approval Warden re-checks the agent, credential, delegation, task, policies, customer entitlements, ownership and budgets, and executes exactly this request only if it is still allowed.</Notice>
                <Field label="Note (optional, max 500 characters)" htmlFor="ap-note"><TextArea id="ap-note" maxLength={500} rows={2} value={note} onChange={(e) => setNote(e.target.value)} /></Field>
                <div className="flex gap-2">
                  <Button variant="primary" disabled={busy} onClick={() => void decide(true)}>{busy ? "Working…" : "Approve and execute"}</Button>
                  <Button disabled={busy} onClick={() => void decide(false)}>Reject</Button>
                </div>
                <p className="text-xs text-zinc-500">Expires {relative(a.expires_at)} ({dateTime(a.expires_at)}).</p>
              </div>
            </Card>
          )}
          {error && <Notice tone="bad">{error}</Notice>}
          <Card title="Outcome">
            <KeyValue items={[
              ["Status", <ApprovalStatusPill status={a.status} />],
              ["Decided", a.decided_at ? dateTime(a.decided_at) : "—"],
              ["Note", a.decision_note ?? "—"],
              ["Execution", a.execution_status ?? "—"],
              ["Upstream status", a.upstream_status ?? "—"],
              ["Original request", <Link to={`/requests/${a.api_request_id}`} className="font-mono text-xs text-indigo-300 hover:underline">{shortId(a.api_request_id)}</Link>],
              ["Execution request", a.execution_request_id ? <Link to={`/requests/${a.execution_request_id}`} className="font-mono text-xs text-indigo-300 hover:underline">{shortId(a.execution_request_id)}</Link> : "—"],
              ["Audit trail", <Link to={`/audit?target_id=${a.id}`} className="text-indigo-300 hover:underline">Events for this approval</Link>],
            ]} />
          </Card>
        </div>
      </div>
    </>
  );
}
