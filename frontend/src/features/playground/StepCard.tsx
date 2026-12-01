import { useEffect, useRef, useState } from "react";
import { CheckCircle2, CircleDashed, CircleHelp, ExternalLink, Loader2, Lock, Play, Search, XCircle } from "lucide-react";
import { demo, explain } from "../../api/demo";
import { Button, Card, Mono, Notice, Pill } from "../../components/ui/primitives";
import { JsonBlock } from "../../components/ui/forms";
import { Loading } from "../../components/ui/states";
import { DecisionPill, ExecutionPill, StatusPill } from "../../components/ui/status";
import { InspectorBody } from "../requests/Requests";
import type { RequestDetail, RequestSummary } from "../../types/api";
import type { DemoSession, DemoStep, RecordedCall } from "../../types/demo";
import { ACTOR_LABEL, STEP_COPY } from "./copy";

const dollars = (cents: number | null | undefined) => (cents == null ? "—" : `$${(cents / 100).toFixed(2)}`);

const STATE_BADGE: Record<string, [React.ReactNode, string]> = {
  done: [<CheckCircle2 key="d" className="h-5 w-5 text-emerald-400" aria-hidden />, "complete"],
  awaiting_decision: [<CircleDashed key="a" className="h-5 w-5 text-amber-400" aria-hidden />, "waiting for your decision"],
  failed: [<XCircle key="f" className="h-5 w-5 text-rose-400" aria-hidden />, "could not continue"],
  unknown: [<CircleHelp key="u" className="h-5 w-5 text-amber-400" aria-hidden />, "outcome unknown"],
  interrupted: [<XCircle key="i" className="h-5 w-5 text-zinc-500" aria-hidden />, "interrupted"],
  running: [<Loader2 key="r" className="h-5 w-5 animate-spin text-indigo-300" aria-hidden />, "running"],
  locked: [<Lock key="l" className="h-4 w-4 text-zinc-600" aria-hidden />, "not yet available"],
  ready: [<Play key="p" className="h-4 w-4 text-indigo-300" aria-hidden />, "ready"],
};

export function StepCard({ number, step, session, running, anyRunning, waiting, problem, onRun, onDecide, onInspect, onReload }: {
  number: number; step: DemoStep; session: DemoSession; running: boolean; anyRunning: boolean; waiting: boolean;
  problem: { message: string; reload: boolean } | null; onRun: () => void; onDecide: (approvalId: string, verb: "approve" | "reject") => void;
  onInspect: (requestId: string) => void; onReload: () => void;
}) {
  const copy = STEP_COPY[step.id];
  const isNext = session.next_step === step.id;
  const [icon, label] = STATE_BADGE[running ? "running" : step.state] ?? STATE_BADGE.locked;
  const active = isNext || step.state !== "locked";
  return (
    <article aria-labelledby={`step-${step.id}`}
      className={`min-w-0 rounded-lg border ${isNext ? "border-indigo-500/40 bg-zinc-900" : "border-zinc-800 bg-zinc-900/50"} ${active ? "" : "opacity-60"}`}>
      <header className="flex items-start gap-3 px-4 pt-4">
        <span className="mt-0.5 flex h-6 w-6 flex-none items-center justify-center" title={label}>{icon}<span className="sr-only">{label}</span></span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs tabular-nums text-zinc-500">Step {number}</span>
            <Pill tone="muted">{ACTOR_LABEL[step.actor]}</Pill>
            {(step.actor === "scout" || step.actor === "assistant") && <span className="text-[11px] text-zinc-500">scripted client</span>}
          </div>
          <h3 id={`step-${step.id}`} className="mt-1 font-medium text-zinc-50">{copy.title}</h3>
          <p className="mt-1 text-sm text-zinc-400">{copy.what}</p>
        </div>
      </header>
      <div className="space-y-3 pb-4 pr-4 pt-3 pl-4 sm:pl-[3.25rem]">
        {step.state === "locked" || step.state === "ready" ? <Plan step={step} expect={copy.expect} /> : null}
        {step.id === "complete_delegation" && (step.state === "ready" || waiting) && session.consent_path && (
          <ConsentHelp session={session} waiting={waiting} />
        )}
        {(step.calls ?? []).map((c, i) => <Call key={i} call={c} onInspect={onInspect} />)}
        {step.approval_id && <ApprovalPanel step={step} disabled={anyRunning} running={running} onDecide={onDecide} onInspect={onInspect} />}
        {step.note && step.state !== "done" && (
          <Notice tone={step.state === "unknown" ? "warn" : "muted"}>
            {step.note} {step.state === "unknown" && "Use Inspect on the session's requests below to see what Warden recorded. End the session to start over."}
          </Notice>
        )}
        {step.state === "failed" && (
          <Notice tone="bad">Warden's answer above means this scenario cannot continue (for example, the customer rejected the request). End the session to start again.</Notice>
        )}
        {problem && (
          <div role="alert" className="space-y-2">
            <Notice tone="bad">{problem.message}</Notice>
            {problem.reload && <Button onClick={onReload}>Reload recorded result</Button>}
          </div>
        )}
        {isNext && step.state === "ready" && (
          <Button variant="primary" onClick={onRun} disabled={anyRunning}>
            {running ? <><Loader2 className="h-4 w-4 animate-spin" aria-hidden />Running…</> : <><Play className="h-4 w-4" aria-hidden />
              {step.id === "complete_delegation" ? "I approved it: continue" : step.id === "revoke_delegation" ? "Revoke the delegation" : "Run this step"}</>}
          </Button>
        )}
      </div>
    </article>
  );
}

function Plan({ step, expect }: { step: DemoStep; expect: string }) {
  return (
    <div className="rounded-md border border-zinc-800 bg-zinc-950/60 p-3">
      <div className="mb-1.5 text-xs font-medium text-zinc-500">Requested operation{step.plan.length > 1 ? "s" : ""}</div>
      <ul className="space-y-1">
        {step.plan.map((p, i) => (
          <li key={i} className="flex flex-wrap items-baseline gap-2 text-xs">
            <span className="text-zinc-400">{ACTOR_LABEL[p.actor]}</span>
            <Mono className="break-all text-zinc-200">{p.method} {p.path}</Mono>
            {p.body && <Mono className="break-all text-zinc-500">{JSON.stringify(p.body)}</Mono>}
            {p.credential && <span className="text-zinc-500">({p.credential} credential)</span>}
          </li>
        ))}
      </ul>
      <div className="mt-2 text-xs text-zinc-500">What this tests: <span className="text-zinc-300">{expect}</span></div>
    </div>
  );
}

function ConsentHelp({ session, waiting }: { session: DemoSession; waiting: boolean }) {
  return (
    <div className="space-y-2 rounded-md border border-indigo-500/30 bg-indigo-500/5 p-3 text-sm text-indigo-100">
      <p>
        1. Open the consent page and sign in as <Mono className="text-indigo-100">{session.customer.username}</Mono> with the password shown
        on the right. 2. Review the request and approve it. 3. Come back here and continue.
      </p>
      <a href={session.consent_path!} target="_blank" rel="noopener" className="inline-flex items-center gap-1.5 font-medium text-indigo-300 hover:underline">
        Open the consent page <ExternalLink className="h-3.5 w-3.5" aria-hidden />
      </a>
      {waiting && <p role="status" className="text-amber-200">Warden has not received the customer's decision yet. Approve it on the consent page first.</p>}
    </div>
  );
}

function summarize(call: RecordedCall): string | null {
  const body = call.body as Record<string, unknown> | null;
  if (!body || typeof body !== "object") return null;
  const error = body.error as { code?: string; reason_code?: string } | undefined;
  if (error) return [error.code, error.reason_code].filter(Boolean).join(" · ");
  if (call.path.endsWith("/exchange")) return "Delegated credential issued (kept on the server).";
  if (call.path === "/api/v1/agent/task-grants") return `Task created: ${dollars(body.budget_cents as number)} budget, one refund, this order only.`;
  if (call.path.startsWith("/api/v1/agent/delegation-requests")) return `Consent request ${String(body.status ?? "")}`;
  if (call.method === "REVOKE") return `Delegation ${String(body.status ?? "")}`;
  if (call.status === 202) return `Approval ${String(body.status ?? "")}; nothing executed yet.`;
  if (Array.isArray(body)) return `${body.length} item(s)`;
  if ("refund_id" in body || "amount_cents" in body) return `Refunded ${dollars(body.amount_cents as number)}.`;
  if ("customer_id" in body) return `Order #${String(body.order_id)} of ${String(body.customer_id)}, ${String(body.status)}.`;
  return null;
}

function Call({ call, onInspect }: { call: RecordedCall; onInspect: (id: string) => void }) {
  const g = call.gateway;
  const isGateway = call.path.startsWith("/gateway/");
  const text = summarize(call);
  return (
    <div className="rounded-md border border-zinc-800 bg-zinc-950/60 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0 text-xs">
          <span className="text-zinc-400">{ACTOR_LABEL[call.actor]}</span>{" "}
          <Mono className="break-all text-zinc-200">{call.method} {call.path}</Mono>
          {call.credential && <span className="text-zinc-500"> ({call.credential} credential)</span>}
        </div>
        <Pill tone={call.status < 300 ? "good" : call.status === 401 || call.status === 403 ? "bad" : call.status < 400 ? "warn" : "bad"}>HTTP {call.status}</Pill>
      </div>
      {isGateway && (
        <div className="mt-2 grid gap-2 sm:grid-cols-2">
          <div className="text-xs">
            <div className="text-zinc-500">Authorization</div>
            {g ? <div className="mt-0.5 flex flex-wrap items-center gap-1.5"><DecisionPill decision={g.decision} />{g.reason_code && <Mono>{g.reason_code}</Mono>}</div>
              : <div className="mt-0.5 text-zinc-300">Refused at authentication; no request record.</div>}
          </div>
          <div className="text-xs">
            <div className="text-zinc-500">Execution</div>
            <div className="mt-0.5">{g ? <ExecutionPill status={g.execution_status} upstream={g.upstream_status} /> : <Pill tone="muted">not dispatched</Pill>}</div>
          </div>
        </div>
      )}
      {text && <p className="mt-2 text-xs text-zinc-400">{text}</p>}
      <div className="mt-2 flex flex-wrap items-center gap-3">
        {g && <Button variant="ghost" className="!px-0 text-indigo-300" onClick={() => onInspect(g.request_id)}><Search className="h-3.5 w-3.5" aria-hidden />Inspect</Button>}
        <details className="min-w-0 max-w-full text-xs text-zinc-500">
          <summary className="cursor-pointer select-none hover:text-zinc-300">Response</summary>
          <div className="mt-2"><JsonBlock value={call.body} /></div>
        </details>
        {call.request_id && <span className="font-mono text-[11px] text-zinc-600">request {call.request_id.slice(0, 8)}</span>}
      </div>
    </div>
  );
}

function ApprovalPanel({ step, disabled, running, onDecide, onInspect }: {
  step: DemoStep; disabled: boolean; running: boolean; onDecide: (id: string, verb: "approve" | "reject") => void; onInspect: (id: string) => void;
}) {
  const a = step.approval;
  const d = step.decision_record;
  const verb = step.decision!;
  return (
    <div className="rounded-md border border-amber-500/30 bg-amber-500/5 p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium text-amber-100">Human review: {a?.operation_id} for {dollars(a?.body?.amount_cents)}</span>
        {a && <StatusPill status={a.status} />}
      </div>
      {a && <p className="mt-1 text-xs text-amber-200/80">
        Required by {a.review_requirements.map((r) => r.rule_id).join(", ") || "policy"} · expires {new Date(a.expires_at).toLocaleTimeString()}
      </p>}
      {!d && step.state === "awaiting_decision" && (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <Button variant={verb === "approve" ? "primary" : "danger"} disabled={disabled} onClick={() => onDecide(step.approval_id!, verb)}>
            {running ? <><Loader2 className="h-4 w-4 animate-spin" aria-hidden />Working…</> : verb === "approve" ? "Approve this refund" : "Reject this refund"}
          </Button>
          <span className="text-xs text-zinc-400">
            {verb === "approve" ? "Warden re-checks the stored request, then executes it once." : "It will never execute."}
          </span>
        </div>
      )}
      {d && (
        <div className="mt-3 space-y-1 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-zinc-400">You chose to {d.verb}.</span>
            {d.state === "done" && d.approval_status && <>Warden: <StatusPill status={d.approval_status} /></>}
            {d.status_reason && <Mono>{d.status_reason}</Mono>}
            {d.error_code && <Mono>{d.error_code}</Mono>}
          </div>
          {d.execution_status && (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-zinc-400">Execution:</span><ExecutionPill status={d.execution_status} upstream={d.upstream_status} />
              {d.execution_request_id && (
                <Button variant="ghost" className="!px-0 text-indigo-300" onClick={() => onInspect(d.execution_request_id!)}>
                  <Search className="h-3.5 w-3.5" aria-hidden />Inspect the execution
                </Button>
              )}
            </div>
          )}
          {d.state === "unknown" && <Notice tone="warn">{d.note}</Notice>}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ completion
export function Completion({ session, onInspect }: { session: DemoSession; onInspect: (id: string) => void }) {
  const [rows, setRows] = useState<RequestSummary[] | null>(null);
  useEffect(() => {
    demo.requests().then(setRows, () => setRows([]));
  }, [session]);
  const counts = { ALLOW: 0, DENY: 0, REVIEW: 0 } as Record<string, number>;
  for (const r of rows ?? []) if (r.decision && r.origin === "agent") counts[r.decision] += 1;
  return (
    <Card title="Demonstration complete">
      <p className="text-sm text-zinc-300">
        Every request below was decided by Warden and recorded with its full trace. When you are done, end the session: Warden revokes
        everything it used.
      </p>
      <div className="mt-4 grid grid-cols-3 gap-3">
        {(["ALLOW", "DENY", "REVIEW"] as const).map((k) => (
          <div key={k} className="rounded-md border border-zinc-800 bg-zinc-950/60 p-3 text-center">
            <div className="text-2xl font-semibold tabular-nums text-zinc-50">{rows ? counts[k] : "…"}</div>
            <div className="mt-1"><DecisionPill decision={k} /></div>
          </div>
        ))}
      </div>
      {/* relative: keeps the sr-only column header inside the scroll area instead of widening the page */}
      <div className="relative mt-4 overflow-x-auto">
        <table className="w-full text-left text-xs">
          <caption className="sr-only">Gateway requests of this session</caption>
          <thead className="text-zinc-500"><tr><th className="py-1 pr-3 font-medium">Agent</th><th className="py-1 pr-3 font-medium">Operation</th>
            <th className="py-1 pr-3 font-medium">Decision</th><th className="py-1 pr-3 font-medium">Execution</th><th className="py-1 font-medium"><span className="sr-only">Inspect</span></th></tr></thead>
          <tbody className="divide-y divide-zinc-800">
            {(rows ?? []).map((r) => (
              <tr key={r.id}>
                <td className="py-1.5 pr-3 text-zinc-300">{r.agent.name}{r.origin === "approval_execution" && <span className="text-zinc-500"> (approved execution)</span>}</td>
                <td className="py-1.5 pr-3"><Mono>{r.operation_id ?? r.method}</Mono></td>
                <td className="py-1.5 pr-3"><DecisionPill decision={r.decision} /> <Mono className="text-zinc-500">{r.reason_code}</Mono></td>
                <td className="py-1.5 pr-3"><ExecutionPill status={r.execution_status} upstream={r.upstream_status} /></td>
                <td className="py-1.5 text-right"><button type="button" className="text-indigo-300 hover:underline" onClick={() => onInspect(r.id)}>Inspect</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ inspector (reuses the dashboard inspector body)
export function InspectorDrawer({ requestId, onClose }: { requestId: string | null; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [detail, setDetail] = useState<RequestDetail | null>(null);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (requestId && !d.open) d.showModal();
    if (!requestId && d.open) d.close();
    setDetail(null);
    setError(null);
    if (requestId) demo.request(requestId).then(setDetail, setError);
  }, [requestId]);
  return (
    <dialog ref={ref} onClose={onClose} aria-label="Authorization request inspector"
      className="m-0 ml-auto h-full max-h-none w-[min(64rem,100vw)] max-w-none border-l border-zinc-800 bg-zinc-950 p-0 text-zinc-100 backdrop:bg-black/60">
      {requestId && (
        <div className="flex h-full flex-col">
          <header className="flex items-center justify-between gap-3 border-b border-zinc-800 px-5 py-3">
            <div className="min-w-0">
              <div className="text-xs text-zinc-500">Request inspector</div>
              <div className="flex flex-wrap items-center gap-2">
                <Mono className="text-sm text-zinc-50">{detail?.operation_id ?? "…"}</Mono>
                {detail && <DecisionPill decision={detail.decision} />}
              </div>
            </div>
            <Button onClick={onClose}>Close</Button>
          </header>
          <div className="flex-1 overflow-y-auto px-5 py-5">
            {error ? <Notice tone="bad">{explain(error)}</Notice> : detail ? (
              <InspectorBody d={detail} linked={false} approverLabel="you (through the demo operator)" />
            ) : <Loading label="Loading Warden's record…" />}
          </div>
        </div>
      )}
    </dialog>
  );
}
