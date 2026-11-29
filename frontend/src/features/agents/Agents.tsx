import { Copy, KeyRound, Plus } from "lucide-react";
import { useState } from "react";
import { agents } from "../../api/admin";
import { ApiError, describe } from "../../api/client";
import { Button, Card, KeyValue, Mono, Notice, PageHeader, Pill } from "../../components/ui/primitives";
import { ConfirmDialog, Dialog } from "../../components/ui/Dialog";
import { Field, Input, Select } from "../../components/ui/forms";
import { Async } from "../../components/ui/states";
import { Table } from "../../components/ui/Table";
import { StatusPill } from "../../components/ui/status";
import { useResource } from "../../hooks/useResource";
import { dateTime, relative, shortId } from "../../lib/format";
import { Link, navigate } from "../../lib/router";
import { useAdmin } from "../../lib/session";
import type { Agent, Credential, CredentialIssued } from "../../types/api";

const TYPE_HELP = {
  independent: "Acts with organization-granted permissions. Never carries customer authority.",
  delegated: "Acts for a customer only after consent, within a delegation and a task.",
};

export function AgentList() {
  const list = useResource(() => agents.list(), []);
  const [creating, setCreating] = useState(false);
  return (
    <>
      <PageHeader title="Agents" description="External AI agents registered with this organization."
        actions={<Button variant="primary" onClick={() => setCreating(true)}><Plus className="h-4 w-4" aria-hidden /> Register agent</Button>} />
      <Async resource={list} empty={(rows) => (rows.length ? null : <p className="rounded-lg border border-dashed border-zinc-800 py-10 text-center text-sm text-zinc-500">No agents registered yet.</p>)}>
        {(rows) => (
          <Table label="Agents" rows={rows} rowKey={(a) => a.id} href={(a) => `/agents/${a.id}`} columns={[
            { header: "Name", cell: (a) => <><div className="text-zinc-100">{a.name}</div>{a.description && <div className="text-xs text-zinc-500">{a.description}</div>}</> },
            { header: "Type", cell: (a) => <Pill tone={a.agent_type === "delegated" ? "info" : "neutral"} title={TYPE_HELP[a.agent_type]}>{a.agent_type}</Pill> },
            { header: "Status", cell: (a) => <StatusPill status={a.status} /> },
            { header: "ID", cell: (a) => <Mono>{shortId(a.id)}</Mono> },
            { header: "Registered", cell: (a) => <span className="text-zinc-400">{relative(a.created_at)}</span> },
          ]} />
        )}
      </Async>
      <RegisterDialog open={creating} onClose={() => setCreating(false)} onCreated={(a) => navigate(`/agents/${a.id}`)} />
    </>
  );
}

function RegisterDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (a: Agent) => void }) {
  const { csrf_token } = useAdmin();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [type, setType] = useState<"independent" | "delegated">("independent");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      onCreated(await agents.create({ name: name.trim(), description: description.trim() || null, agent_type: type }, csrf_token));
      onClose();
    } catch (e) {
      setError(e instanceof ApiError && e.status === 409 ? "An agent with this name already exists." : describe(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} title="Register agent" onClose={onClose} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" onClick={() => void submit()} disabled={busy || !name.trim()}>{busy ? "Registering…" : "Register"}</Button>
    </>}>
      <Field label="Name" htmlFor="agent-name"><Input id="agent-name" maxLength={100} value={name} onChange={(e) => setName(e.target.value)} /></Field>
      <Field label="Description (optional)" htmlFor="agent-desc"><Input id="agent-desc" maxLength={500} value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
      <Field label="Type" htmlFor="agent-type" hint={TYPE_HELP[type]}>
        <Select id="agent-type" value={type} onChange={(e) => setType(e.target.value as "independent" | "delegated")}>
          <option value="independent">Independent</option><option value="delegated">Delegated</option>
        </Select>
      </Field>
      <p className="text-xs text-zinc-500">Registration grants nothing. Policies decide what an agent may do.</p>
      {error && <p role="alert" className="text-sm text-rose-300">{error}</p>}
    </Dialog>
  );
}

type Action = "suspend" | "reactivate" | "revoke";
const ACTION_TEXT: Record<Action, [string, string, boolean]> = {
  suspend: ["Suspend agent", "Suspended agents are denied on every request until reactivated. Credentials stay issued.", true],
  reactivate: ["Reactivate agent", "The agent's valid credentials work again. Policies still apply.", false],
  revoke: ["Revoke agent", "Revocation is irreversible. Every request is denied permanently; operations already dispatched are not recalled.", true],
};

export function AgentDetail({ id }: { id: string }) {
  const { csrf_token } = useAdmin();
  const agent = useResource(() => agents.get(id), [id]);
  const creds = useResource(() => agents.credentials(id), [id]);
  const [action, setAction] = useState<Action | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [issuing, setIssuing] = useState(false);
  const [revoking, setRevoking] = useState<Credential | null>(null);
  const run = async () => {
    if (!action) return;
    setBusy(true);
    setError(null);
    try {
      await agents.lifecycle(id, action, csrf_token);
      setAction(null);
      agent.reload();
    } catch (e) {
      setError(describe(e));
    } finally {
      setBusy(false);
    }
  };
  const revokeCred = async () => {
    if (!revoking) return;
    setBusy(true);
    try {
      await agents.revokeCredential(id, revoking.id, csrf_token);
      setRevoking(null);
      creds.reload();
    } catch (e) {
      setError(describe(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Async resource={agent}>
      {(a) => (
        <>
          <PageHeader back={{ to: "/agents", label: "Agents" }} title={<span className="flex items-center gap-2">{a.name} <StatusPill status={a.status} /></span>}
            description={a.description ?? undefined}
            actions={<>
              {a.status === "active" && <Button onClick={() => setAction("suspend")}>Suspend</Button>}
              {a.status === "suspended" && <Button onClick={() => setAction("reactivate")}>Reactivate</Button>}
              {a.status !== "revoked" && <Button variant="danger" onClick={() => setAction("revoke")}>Revoke</Button>}
            </>} />
          {error && <div className="mb-4"><Notice tone="bad">{error}</Notice></div>}
          <div className="grid gap-6 lg:grid-cols-3">
            <Card title="Agent">
              <KeyValue items={[
                ["ID", <Mono>{a.id}</Mono>], ["Type", <>{a.agent_type} <div className="text-xs text-zinc-500">{TYPE_HELP[a.agent_type]}</div></>],
                ["Registered", dateTime(a.created_at)], ["Updated", dateTime(a.updated_at)],
                ["Activity", <Link to={`/requests?agent_id=${a.id}`} className="text-indigo-300 hover:underline">Gateway requests</Link>],
              ]} />
            </Card>
            <Card title="Credentials" className="lg:col-span-2"
              actions={a.status !== "revoked" && <Button variant="primary" onClick={() => setIssuing(true)}><KeyRound className="h-4 w-4" aria-hidden /> Issue credential</Button>}>
              <Async resource={creds} empty={(rows) => (rows.length ? null : <p className="text-sm text-zinc-500">No credentials issued.</p>)}>
                {(rows) => (
                  <Table label="Credentials" rows={rows} rowKey={(c) => c.id} columns={[
                    { header: "Label", cell: (c) => c.label ?? <span className="text-zinc-500">—</span> },
                    { header: "Purpose", cell: (c) => <Pill tone={c.purpose === "independent" || c.purpose === "bootstrap" ? "neutral" : "info"}>{c.purpose}</Pill> },
                    { header: "Status", cell: (c) => <StatusPill status={c.status} /> },
                    { header: "Expires", cell: (c) => <span className="text-zinc-400" title={dateTime(c.expires_at)}>{relative(c.expires_at)}</span> },
                    { header: "ID", cell: (c) => <Mono>{shortId(c.id)}</Mono> },
                    { header: "", className: "text-right", cell: (c) => c.status === "active" ? <Button variant="ghost" onClick={() => setRevoking(c)}>Revoke</Button> : null },
                  ]} />
                )}
              </Async>
              <p className="mt-3 text-xs text-zinc-500">Only metadata is stored and shown. Delegated and task credentials are issued by the consent and task flows, not here.</p>
            </Card>
          </div>
          {action && (
            <ConfirmDialog open title={ACTION_TEXT[action][0]} body={<p>{ACTION_TEXT[action][1]}</p>} confirmLabel={ACTION_TEXT[action][0]}
              danger={ACTION_TEXT[action][2]} busy={busy} onConfirm={() => void run()} onCancel={() => setAction(null)} />
          )}
          <ConfirmDialog open={revoking !== null} title="Revoke credential" danger busy={busy} confirmLabel="Revoke credential"
            body={<p>The credential <Mono>{revoking?.label ?? shortId(revoking?.id)}</Mono> stops working on its next request. This cannot be undone.</p>}
            onConfirm={() => void revokeCred()} onCancel={() => setRevoking(null)} />
          {issuing && <IssueDialog agentId={a.id} onClose={() => { setIssuing(false); creds.reload(); }} />}
        </>
      )}
    </Async>
  );
}

/** The plaintext token lives only in this component's state and is dropped when the dialog closes. */
function IssueDialog({ agentId, onClose }: { agentId: string; onClose: () => void }) {
  const { csrf_token } = useAdmin();
  const [label, setLabel] = useState("");
  const [hours, setHours] = useState("");
  const [issued, setIssued] = useState<CredentialIssued | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const ttl = hours.trim() ? Math.round(Number(hours) * 3600) : null;
      setIssued(await agents.issue(agentId, { label: label.trim() || null, ttl_seconds: ttl }, csrf_token));
    } catch (e) {
      setError(e instanceof ApiError && e.status === 422 ? "The label or lifetime is not valid (lifetime is bounded by the server)." : describe(e));
    } finally {
      setBusy(false);
    }
  };
  const close = () => {
    setIssued(null);
    onClose();
  };
  const copy = async () => {
    if (!issued) return;
    try {
      await navigator.clipboard.writeText(issued.token);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };
  return (
    <Dialog open title={issued ? "Credential issued" : "Issue credential"} onClose={close} footer={issued
      ? <Button variant="primary" onClick={close}>I have stored it</Button>
      : <><Button onClick={close} disabled={busy}>Cancel</Button><Button variant="primary" onClick={() => void submit()} disabled={busy}>{busy ? "Issuing…" : "Issue"}</Button></>}>
      {issued ? (
        <>
          <Notice tone="warn">Copy this credential now. It is shown only once and cannot be retrieved later; Warden stores only its hash.</Notice>
          <div className="flex items-center gap-2">
            <code data-testid="issued-token" className="min-w-0 flex-1 break-all rounded-md border border-zinc-700 bg-zinc-950 p-2 font-mono text-xs text-zinc-100">{issued.token}</code>
            <Button onClick={() => void copy()} aria-label="Copy credential"><Copy className="h-4 w-4" aria-hidden />{copied ? "Copied" : "Copy"}</Button>
          </div>
          <KeyValue items={[["Purpose", issued.purpose], ["Expires", dateTime(issued.expires_at)], ["Label", issued.label ?? "—"]]} />
        </>
      ) : (
        <>
          <Field label="Label (optional)" htmlFor="cred-label"><Input id="cred-label" maxLength={64} value={label} onChange={(e) => setLabel(e.target.value)} /></Field>
          <Field label="Lifetime in hours (optional)" htmlFor="cred-ttl" hint="Leave empty for the server default. The server enforces the maximum.">
            <Input id="cred-ttl" inputMode="decimal" value={hours} onChange={(e) => setHours(e.target.value.replace(/[^0-9.]/g, ""))} />
          </Field>
          {error && <p role="alert" className="text-sm text-rose-300">{error}</p>}
        </>
      )}
    </Dialog>
  );
}
