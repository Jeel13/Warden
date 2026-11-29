import { useState } from "react";
import { delegations, tasks } from "../../api/admin";
import { describe } from "../../api/client";
import { Button, Card, KeyValue, Mono, Notice, PageHeader } from "../../components/ui/primitives";
import { ConfirmDialog } from "../../components/ui/Dialog";
import { Async } from "../../components/ui/states";
import { Table } from "../../components/ui/Table";
import { useResource } from "../../hooks/useResource";
import { dateTime, isPast, money, relative, shortId } from "../../lib/format";
import { Link } from "../../lib/router";
import { useAdmin } from "../../lib/session";
import { BudgetBar, Constraints, EffectiveStatus, Ops, Reservations, useNames } from "./shared";

const BOUNDARY = "A delegation is an upper bound: the customer's consented operations, resources, limits and lifetime. It grants nothing by itself. Every request still needs an allow policy, current customer entitlements, resource ownership and, for budget-consuming operations, a task.";

export function DelegationList() {
  const list = useResource(() => delegations.list(), []);
  const names = useNames();
  return (
    <>
      <PageHeader title="Delegations" description={BOUNDARY} />
      <Async resource={list} empty={(rows) => (rows.length ? null : <p className="rounded-lg border border-dashed border-zinc-800 py-10 text-center text-sm text-zinc-500">No delegations. They are created when a customer approves an agent's consent request.</p>)}>
        {(rows) => (
          <Table label="Delegations" rows={rows} rowKey={(d) => d.id} href={(d) => `/delegations/${d.id}`} columns={[
            { header: "Agent", cell: (d) => names.agent(d.agent_id) },
            { header: "Customer", cell: (d) => <Mono>{d.subject}</Mono> },
            { header: "Service", cell: (d) => names.service(d.service_id) },
            { header: "Operations", cell: (d) => <Ops ops={d.operations} /> },
            { header: "Budget used", cell: (d) => <span className="tabular-nums">{money(d.budget_used_cents)} / {money(d.budget_cents)}</span> },
            { header: "Status", cell: (d) => <EffectiveStatus status={d.status} expiresAt={d.expires_at} /> },
            { header: "Expires", cell: (d) => <span className="text-zinc-400">{relative(d.expires_at)}</span> },
          ]} />
        )}
      </Async>
    </>
  );
}

export function DelegationDetail({ id }: { id: string }) {
  const { csrf_token } = useAdmin();
  const d = useResource(() => delegations.get(id), [id]);
  const budget = useResource(() => delegations.budget(id), [id]);
  const childTasks = useResource(async () => (await tasks.list()).filter((t) => t.delegation_id === id), [id]);
  const names = useNames();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const revoke = async () => {
    setBusy(true);
    setError(null);
    try {
      await delegations.revoke(id, csrf_token);
      setConfirm(false);
      d.reload();
      childTasks.reload();
    } catch (e) {
      setError(describe(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Async resource={d}>
      {(x) => (
        <>
          <PageHeader back={{ to: "/delegations", label: "Delegations" }}
            title={<span className="flex items-center gap-2">Delegation <Mono className="text-base">{shortId(x.id)}</Mono> <EffectiveStatus status={x.status} expiresAt={x.expires_at} /></span>}
            description={BOUNDARY}
            actions={x.status === "active" && !isPast(x.expires_at) && <Button variant="danger" onClick={() => setConfirm(true)}>Revoke delegation</Button>} />
          {error && <div className="mb-4"><Notice tone="bad">{error}</Notice></div>}
          <div className="grid gap-6 lg:grid-cols-3">
            <Card title="Scope">
              <KeyValue items={[
                ["Agent", <Link to={`/agents/${x.agent_id}`} className="text-indigo-300 hover:underline">{names.agent(x.agent_id)}</Link>],
                ["Customer reference", <Mono>{x.subject}</Mono>],
                ["Service", names.service(x.service_id)],
                ["Operations", <Ops ops={x.operations} />],
                ["Resources", <Constraints value={x.resource_constraints} />],
                ["Per-operation limit", money(x.max_amount_cents)],
                ["Created", dateTime(x.created_at)],
                ["Expires", dateTime(x.expires_at)],
                ...(x.revoked_at ? [["Revoked", `${dateTime(x.revoked_at)} by ${x.revoked_by ?? "unknown"}`] as [string, string]] : []),
              ]} />
            </Card>
            <Card title="Cumulative budget" className="lg:col-span-2">
              <Async resource={budget}>{(b) => <BudgetBar b={b} />}</Async>
            </Card>
            <Card title="Task grants" className="lg:col-span-3">
              <Async resource={childTasks} empty={(rows) => (rows.length ? null : <p className="text-sm text-zinc-500">No tasks created under this delegation.</p>)}>
                {(rows) => (
                  <Table label="Task grants" rows={rows} rowKey={(t) => t.id} href={(t) => `/task-grants/${t.id}`} columns={[
                    { header: "Task", cell: (t) => <Mono>{shortId(t.id)}</Mono> },
                    { header: "Operations", cell: (t) => <Ops ops={t.operations} /> },
                    { header: "Budget", cell: (t) => <span className="tabular-nums">{money(t.budget_used_cents)} / {money(t.budget_cents)}</span> },
                    { header: "Operations used", cell: (t) => <span className="tabular-nums">{t.budget_operations_used} / {t.max_budget_operations}</span> },
                    { header: "Status", cell: (t) => <EffectiveStatus status={t.status} expiresAt={t.expires_at} /> },
                  ]} />
                )}
              </Async>
            </Card>
            <Card title="Reservations" className="lg:col-span-3">
              <Async resource={budget}>{(b) => <Reservations b={b} />}</Async>
            </Card>
          </div>
          <ConfirmDialog open={confirm} title="Revoke delegation" danger busy={busy} confirmLabel="Revoke delegation"
            body={<p>Revoking ends this delegation, its tasks and every credential derived from it on their next request. Operations already dispatched are not recalled. This cannot be undone.</p>}
            onConfirm={() => void revoke()} onCancel={() => setConfirm(false)} />
        </>
      )}
    </Async>
  );
}
