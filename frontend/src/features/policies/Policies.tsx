import { Plus } from "lucide-react";
import { useState } from "react";
import { agents, policies, services } from "../../api/admin";
import { ApiError, describe } from "../../api/client";
import { Button, Card, KeyValue, Mono, Notice, PageHeader, Pill } from "../../components/ui/primitives";
import { ConfirmDialog } from "../../components/ui/Dialog";
import { Field, Input, JsonBlock, Select, TextArea } from "../../components/ui/forms";
import { Async, ErrorState, Loading } from "../../components/ui/states";
import { Table } from "../../components/ui/Table";
import { StatusPill } from "../../components/ui/status";
import { useResource } from "../../hooks/useResource";
import { dateTime, relative, shortId } from "../../lib/format";
import { Link, navigate } from "../../lib/router";
import { useAdmin } from "../../lib/session";
import type { Policy, Rule } from "../../types/api";

const ORDER = "Decision order: invalid context, a failed hard boundary, delegation or task check denies first. Then any matching deny rule denies. Without a matching allow rule the request is denied by default. A matching review rule sends an allowed request to human approval. Review never grants access and never overrides a deny.";

const EFFECT_TONE = { allow: "good", deny: "bad", review: "warn" } as const;

function useAgentNames() {
  const a = useResource(() => agents.list(), []);
  return (id: string) => a.data?.find((x) => x.id === id)?.name ?? shortId(id);
}

export function PolicyList() {
  const list = useResource(() => policies.list(), []);
  const agentName = useAgentNames();
  return (
    <>
      <PageHeader title="Policies" description={ORDER}
        actions={<Button variant="primary" onClick={() => navigate("/policies/new")}><Plus className="h-4 w-4" aria-hidden /> New policy</Button>} />
      <Async resource={list} empty={(rows) => (rows.length ? null : <p className="rounded-lg border border-dashed border-zinc-800 py-10 text-center text-sm text-zinc-500">No policies. Everything is denied by default.</p>)}>
        {(rows) => (
          <Table label="Policies" rows={rows} rowKey={(p) => p.id} href={(p) => `/policies/${p.id}`} columns={[
            { header: "Name", cell: (p) => <><div className="text-zinc-100">{p.name}</div>{p.description && <div className="max-w-sm truncate text-xs text-zinc-500">{p.description}</div>}</> },
            { header: "Agents", cell: (p) => <span className="text-sm">{p.target.agent_ids.map(agentName).join(", ")}{p.target.agent_type && <span className="text-xs text-zinc-500"> ({p.target.agent_type})</span>}</span> },
            { header: "Operations", cell: (p) => <div className="flex flex-wrap gap-1">{p.target.operation_ids.map((o) => <Mono key={o}>{o}</Mono>)}</div> },
            { header: "Rules", cell: (p) => <div className="flex flex-wrap gap-1">{p.rules.map((r) => <Pill key={r.id} tone={EFFECT_TONE[r.effect]}>{r.effect}</Pill>)}</div> },
            { header: "Version", cell: (p) => <span className="tabular-nums">v{p.version}</span> },
            { header: "Status", cell: (p) => <StatusPill status={p.enabled ? "enabled" : "disabled"} /> },
          ]} />
        )}
      </Async>
    </>
  );
}

function RuleView({ rule }: { rule: Rule }) {
  return (
    <div className="rounded-md border border-zinc-800 p-3">
      <div className="mb-2 flex items-center gap-2"><Pill tone={EFFECT_TONE[rule.effect]}>{rule.effect}</Pill><Mono>{rule.id}</Mono></div>
      {rule.conditions.length === 0 ? <p className="text-xs text-zinc-500">No conditions: matches every request in the target.</p> : (
        <ul className="space-y-1">
          {rule.conditions.map((c, i) => (
            <li key={i} className="font-mono text-xs text-zinc-300">
              {String(c.field)} <span className="text-indigo-300">{String(c.op)}</span> {"value_from" in c ? <span className="text-zinc-400">{String(c.value_from)}</span> : JSON.stringify(c.value)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function PolicyDetail({ id }: { id: string }) {
  const { csrf_token } = useAdmin();
  const policy = useResource(() => policies.get(id), [id]);
  const agentName = useAgentNames();
  const [toggle, setToggle] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async (p: Policy) => {
    setBusy(true);
    setError(null);
    try {
      await policies.setEnabled(p.id, !p.enabled, p.version, csrf_token);
      setToggle(false);
    } catch (e) {
      setError(e instanceof ApiError && e.code === "version_conflict" ? "This policy changed since you loaded it. The latest version is shown now; review it and try again." : describe(e));
      setToggle(false);
    } finally {
      setBusy(false);
      policy.reload();
    }
  };
  return (
    <Async resource={policy}>
      {(p) => (
        <>
          <PageHeader back={{ to: "/policies", label: "Policies" }}
            title={<span className="flex items-center gap-2">{p.name} <StatusPill status={p.enabled ? "enabled" : "disabled"} /> <Pill tone="muted">v{p.version}</Pill></span>}
            description={p.description ?? undefined}
            actions={<>
              <Button onClick={() => navigate(`/policies/${p.id}/edit`)}>Edit</Button>
              <Button variant={p.enabled ? "danger" : "primary"} onClick={() => setToggle(true)}>{p.enabled ? "Disable" : "Enable"}</Button>
            </>} />
          {error && <div className="mb-4"><Notice tone="warn">{error}</Notice></div>}
          <div className="grid gap-6 lg:grid-cols-3">
            <Card title="Target">
              <KeyValue items={[
                ["Agents", p.target.agent_ids.map((a) => <div key={a}><Link to={`/agents/${a}`} className="text-indigo-300 hover:underline">{agentName(a)}</Link></div>)],
                ["Agent type", p.target.agent_type ?? "any"],
                ["Operations", p.target.operation_ids.map((o) => <div key={o}><Mono>{o}</Mono></div>)],
                ["Service", <Mono>{shortId(p.service_id)}</Mono>],
                ["Updated", <span title={dateTime(p.updated_at)}>{relative(p.updated_at)}</span>],
                ["History", <Link to={`/audit?target_id=${p.id}`} className="text-indigo-300 hover:underline">Audit events</Link>],
              ]} />
            </Card>
            <Card title="Rules" className="lg:col-span-2">
              <div className="space-y-2">{p.rules.map((r) => <RuleView key={r.id} rule={r} />)}</div>
              <p className="mt-3 text-xs text-zinc-500">{ORDER}</p>
            </Card>
          </div>
          <ConfirmDialog open={toggle} title={p.enabled ? "Disable policy" : "Enable policy"} danger={p.enabled} busy={busy}
            confirmLabel={p.enabled ? "Disable" : "Enable"} onConfirm={() => void run(p)} onCancel={() => setToggle(false)}
            body={<p>{p.enabled ? "Requests that relied on this policy's allow rules will be denied by default. Pending approvals that depended on it are invalidated when someone tries to approve them." : "Its rules apply to the next matching request."} The change is recorded with version v{p.version + 1}.</p>} />
        </>
      )}
    </Async>
  );
}

const EXAMPLE_RULES = [
  { id: "owned-order", effect: "allow", conditions: [{ field: "resource.owner_id", op: "eq", value_from: "principal.delegated_user_id" }] },
  { id: "large-refund-review", effect: "review", conditions: [{ field: "request.body.amount_cents", op: "gt", value: 5000 }] },
];

interface Draft { service_id: string; name: string; description: string; target: string; rules: string }

const fromPolicy = (p: Policy): Draft => ({
  service_id: p.service_id, name: p.name, description: p.description ?? "",
  target: JSON.stringify(p.target, null, 2), rules: JSON.stringify(p.rules, null, 2),
});

export function PolicyEditor({ id }: { id?: string }) {
  const existing = useResource(() => (id ? policies.get(id) : Promise.resolve(null)), [id]);
  const serviceList = useResource(() => services.list(), []);
  if (existing.error) return <ErrorState error={existing.error} onRetry={existing.reload} />;
  if (existing.loading && !existing.data && id) return <Loading />;
  if (!serviceList.data) return serviceList.error ? <ErrorState error={serviceList.error} /> : <Loading />;
  return <EditorForm key={existing.data?.id ?? "new"} existing={existing.data} serviceIds={serviceList.data.map((s) => [s.id, s.name] as [string, string])} />;
}

function EditorForm({ existing, serviceIds }: { existing: Policy | null; serviceIds: [string, string][] }) {
  const { csrf_token } = useAdmin();
  const [draft, setDraft] = useState<Draft>(existing ? fromPolicy(existing) : {
    service_id: serviceIds[0]?.[0] ?? "", name: "", description: "",
    target: JSON.stringify({ agent_ids: ["<agent id>"], operation_ids: ["orders.refund"], agent_type: "delegated" }, null, 2),
    rules: JSON.stringify(EXAMPLE_RULES, null, 2),
  });
  const [base, setBase] = useState<Policy | null>(existing);
  const [conflict, setConflict] = useState<Policy | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof Draft) => (v: string) => setDraft((d) => ({ ...d, [k]: v }));
  const save = async () => {
    setError(null);
    let target: unknown, rules: unknown;
    try {
      target = JSON.parse(draft.target);
      rules = JSON.parse(draft.rules);
    } catch {
      setError("Target and rules must be valid JSON.");
      return;
    }
    setBusy(true);
    try {
      const body = { name: draft.name.trim(), description: draft.description.trim() || null, target, rules };
      const saved = base
        ? await policies.update(base.id, { expected_version: base.version, ...body }, csrf_token)
        : await policies.create({ service_id: draft.service_id, ...body }, csrf_token);
      navigate(`/policies/${saved.id}`);
    } catch (e) {
      if (e instanceof ApiError && e.code === "version_conflict" && base) {
        setConflict(await policies.get(base.id));
      } else if (e instanceof ApiError && (e.code === "invalid_policy" || e.code === "validation_error")) {
        setError(`The server rejected the policy${e.detail ? `: ${e.detail}` : "."}`);
      } else if (e instanceof ApiError && e.status === 409) {
        setError("A policy with this name already exists.");
      } else {
        setError(describe(e));
      }
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <PageHeader back={{ to: base ? `/policies/${base.id}` : "/policies", label: base ? base.name : "Policies" }}
        title={base ? `Edit ${base.name}` : "New policy"}
        description={base ? `Editing version v${base.version}. Saving creates v${base.version + 1} only if nobody else changed it meanwhile.` : "The backend validates the definition strictly; unknown keys and invalid values are rejected."} />
      {conflict && (
        <div className="mb-4 space-y-3">
          <Notice tone="warn">
            Another administrator saved version v{conflict.version} while you were editing v{base?.version}. Nothing was overwritten. Your draft is kept below.
          </Notice>
          <Card title={`Current server version v${conflict.version}`}><JsonBlock value={{ name: conflict.name, description: conflict.description, target: conflict.target, rules: conflict.rules, enabled: conflict.enabled }} /></Card>
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => { setDraft(fromPolicy(conflict)); setBase(conflict); setConflict(null); }}>Discard my draft and load v{conflict.version}</Button>
            <Button variant="primary" onClick={() => { setBase(conflict); setConflict(null); }}>Keep my draft and apply it on top of v{conflict.version}</Button>
          </div>
        </div>
      )}
      <div className="grid gap-6 lg:grid-cols-3">
        <Card title="Definition" className="lg:col-span-2">
          <div className="space-y-4">
            {!base && (
              <Field label="Service" htmlFor="p-service">
                <Select id="p-service" value={draft.service_id} onChange={(e) => set("service_id")(e.target.value)}>
                  {serviceIds.map(([sid, name]) => <option key={sid} value={sid}>{name}</option>)}
                </Select>
              </Field>
            )}
            <Field label="Name" htmlFor="p-name"><Input id="p-name" maxLength={100} value={draft.name} onChange={(e) => set("name")(e.target.value)} /></Field>
            <Field label="Description" htmlFor="p-desc"><Input id="p-desc" maxLength={500} value={draft.description} onChange={(e) => set("description")(e.target.value)} /></Field>
            <Field label="Target (JSON)" htmlFor="p-target" hint="agent_ids and operation_ids are required; agent_type is optional (independent or delegated).">
              <TextArea id="p-target" rows={7} spellCheck={false} value={draft.target} onChange={(e) => set("target")(e.target.value)} />
            </Field>
            <Field label="Rules (JSON)" htmlFor="p-rules" hint="A list of rules, each with id, effect (allow, deny or review) and conditions.">
              <TextArea id="p-rules" rows={16} spellCheck={false} value={draft.rules} onChange={(e) => set("rules")(e.target.value)} />
            </Field>
            {error && <p role="alert" className="text-sm text-rose-300">{error}</p>}
            <div className="flex gap-2">
              <Button variant="primary" disabled={busy || !!conflict || !draft.name.trim()} onClick={() => void save()}>{busy ? "Saving…" : base ? `Save as v${base.version + 1}` : "Create policy"}</Button>
              <Button onClick={() => navigate(base ? `/policies/${base.id}` : "/policies")}>Cancel</Button>
            </div>
          </div>
        </Card>
        <Card title="Reference">
          <div className="space-y-3 text-sm text-zinc-400">
            <p>{ORDER}</p>
            <p>Conditions compare a field with a literal <Mono>value</Mono> or another field via <Mono>value_from</Mono>. Fields include <Mono>request.body.*</Mono>, <Mono>request.path.*</Mono>, <Mono>resource.owner_id</Mono>, <Mono>resource.attributes.*</Mono>, <Mono>action.*</Mono> and <Mono>principal.*</Mono>. Operators: <Mono>eq</Mono>, <Mono>neq</Mono>, <Mono>gt</Mono>, <Mono>gte</Mono>, <Mono>lt</Mono>, <Mono>lte</Mono>, <Mono>in</Mono>, <Mono>not_in</Mono> and <Mono>exists</Mono>.</p>
            <p>Example rules:</p>
            <JsonBlock value={EXAMPLE_RULES} />
          </div>
        </Card>
      </div>
    </>
  );
}
