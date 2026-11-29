import { useState } from "react";
import { tasks } from "../../api/admin";
import { describe } from "../../api/client";
import { Button, Card, KeyValue, Mono, Notice, PageHeader } from "../../components/ui/primitives";
import { ConfirmDialog } from "../../components/ui/Dialog";
import { Async } from "../../components/ui/states";
import { Table } from "../../components/ui/Table";
import { useResource } from "../../hooks/useResource";
import { dateTime, isPast, money, relative, shortId } from "../../lib/format";
import { Link } from "../../lib/router";
import { useAdmin } from "../../lib/session";
import type { TaskGrant } from "../../types/api";
import { BudgetBar, Constraints, EffectiveStatus, Ops, Reservations, useNames } from "./shared";

const ABOUT = "A task narrows its delegation to specific operations, resources, a budget and a number of budget-consuming operations, for a short time. Administrators can inspect and revoke tasks, never widen them.";

export function TaskList() {
  const list = useResource(() => tasks.list(), []);
  const names = useNames();
  return (
    <>
      <PageHeader title="Task grants" description={ABOUT} />
      <Async resource={list} empty={(rows) => (rows.length ? null : <p className="rounded-lg border border-dashed border-zinc-800 py-10 text-center text-sm text-zinc-500">No task grants. Delegated agents create them for specific work.</p>)}>
        {(rows) => (
          <Table label="Task grants" rows={rows} rowKey={(t) => t.id} href={(t) => `/task-grants/${t.id}`} columns={[
            { header: "Task", cell: (t) => <Mono>{shortId(t.id)}</Mono> },
            { header: "Agent", cell: (t) => names.agent(t.agent_id) },
            { header: "Delegation", cell: (t) => <Link to={`/delegations/${t.delegation_id}`} className="font-mono text-xs text-indigo-300 hover:underline">{shortId(t.delegation_id)}</Link> },
            { header: "Operations", cell: (t) => <Ops ops={t.operations} /> },
            { header: "Budget", cell: (t) => <span className="tabular-nums">{money(t.budget_used_cents)} / {money(t.budget_cents)}</span> },
            { header: "Ops used", cell: (t) => <span className="tabular-nums">{t.budget_operations_used} / {t.max_budget_operations}</span> },
            { header: "Status", cell: (t) => <EffectiveStatus status={t.status} expiresAt={t.expires_at} /> },
            { header: "Expires", cell: (t) => <span className="text-zinc-400">{relative(t.expires_at)}</span> },
          ]} />
        )}
      </Async>
    </>
  );
}

function Exhaustion({ t }: { t: TaskGrant }) {
  const opsLeft = t.max_budget_operations - t.budget_operations_used;
  const moneyLeft = t.budget_cents === null ? null : t.budget_cents - t.budget_used_cents;
  if (t.status !== "active" || isPast(t.expires_at)) {
    return <Notice tone="muted">This task is no longer active ({t.status === "active" ? "expired" : t.status}). It cannot authorize any further operation.</Notice>;
  }
  if (opsLeft <= 0) {
    return (
      <Notice tone="warn">
        All {t.max_budget_operations} budget-consuming operation{t.max_budget_operations === 1 ? "" : "s"} of this task are used.
        {moneyLeft !== null && moneyLeft > 0 && <> {money(moneyLeft)} of money remains, but</>} it cannot authorize another budget-consuming operation:
        both the operation count and the money limit must allow it. Read-only operations in scope still work until it expires.
      </Notice>
    );
  }
  return null;
}

export function TaskDetail({ id }: { id: string }) {
  const { csrf_token } = useAdmin();
  const t = useResource(() => tasks.get(id), [id]);
  const budget = useResource(() => tasks.budget(id), [id]);
  const names = useNames();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const revoke = async () => {
    setBusy(true);
    setError(null);
    try {
      await tasks.revoke(id, csrf_token);
      setConfirm(false);
      t.reload();
    } catch (e) {
      setError(describe(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Async resource={t}>
      {(x) => (
        <>
          <PageHeader back={{ to: "/task-grants", label: "Task grants" }}
            title={<span className="flex items-center gap-2">Task <Mono className="text-base">{shortId(x.id)}</Mono> <EffectiveStatus status={x.status} expiresAt={x.expires_at} /></span>}
            description={ABOUT}
            actions={x.status === "active" && !isPast(x.expires_at) && <Button variant="danger" onClick={() => setConfirm(true)}>Revoke task</Button>} />
          {error && <div className="mb-4"><Notice tone="bad">{error}</Notice></div>}
          <div className="mb-4"><Exhaustion t={x} /></div>
          <div className="grid gap-6 lg:grid-cols-3">
            <Card title="Scope">
              <KeyValue items={[
                ["Agent", <Link to={`/agents/${x.agent_id}`} className="text-indigo-300 hover:underline">{names.agent(x.agent_id)}</Link>],
                ["Delegation", <Link to={`/delegations/${x.delegation_id}`} className="font-mono text-xs text-indigo-300 hover:underline">{x.delegation_id}</Link>],
                ["Operations", <Ops ops={x.operations} />],
                ["Resources", <Constraints value={x.resource_constraints} />],
                ["Per-operation limit", money(x.max_amount_cents)],
                ["Budget-consuming operations", <span className="tabular-nums">{x.budget_operations_used} used of {x.max_budget_operations}</span>],
                ["Created", dateTime(x.created_at)],
                ["Expires", dateTime(x.expires_at)],
                ...(x.completed_at ? [["Completed", dateTime(x.completed_at)] as [string, string]] : []),
                ...(x.revoked_at ? [["Revoked", dateTime(x.revoked_at)] as [string, string]] : []),
              ]} />
            </Card>
            <Card title="Monetary budget" className="lg:col-span-2"><Async resource={budget}>{(b) => <BudgetBar b={b} />}</Async></Card>
            <Card title="Reservations" className="lg:col-span-3"><Async resource={budget}>{(b) => <Reservations b={b} />}</Async></Card>
          </div>
          <ConfirmDialog open={confirm} title="Revoke task" danger busy={busy} confirmLabel="Revoke task"
            body={<p>The task and its credential stop working on their next request. The parent delegation is unaffected. This cannot be undone.</p>}
            onConfirm={() => void revoke()} onCancel={() => setConfirm(false)} />
        </>
      )}
    </Async>
  );
}
