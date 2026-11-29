import { useState } from "react";
import { services } from "../../api/admin";
import { describe } from "../../api/client";
import { Button, Card, KeyValue, Mono, Notice, PageHeader, Pill } from "../../components/ui/primitives";
import { ConfirmDialog, Dialog } from "../../components/ui/Dialog";
import { Field, Input, JsonBlock, Select } from "../../components/ui/forms";
import { Async } from "../../components/ui/states";
import { Table } from "../../components/ui/Table";
import { StatusPill } from "../../components/ui/status";
import { useResource } from "../../hooks/useResource";
import { dateTime } from "../../lib/format";
import { useAdmin } from "../../lib/session";
import type { Endpoint, Service } from "../../types/api";

const RISK_TONE: Record<string, "good" | "warn" | "bad" | "neutral"> = { low: "good", medium: "warn", high: "bad" };

export function ServiceList() {
  const list = useResource(() => services.list(), []);
  return (
    <>
      <PageHeader title="Services" description="Registered upstream services. Warden forwards only to the configured MerchantHub origin and only for registered endpoints." />
      <Async resource={list} empty={(rows) => (rows.length ? null : <p className="rounded-lg border border-dashed border-zinc-800 py-10 text-center text-sm text-zinc-500">No services registered. Run the seed command.</p>)}>
        {(rows) => (
          <Table label="Services" rows={rows} rowKey={(s) => s.id} href={(s) => `/services/${s.id}`} columns={[
            { header: "Name", cell: (s) => s.name },
            { header: "Slug", cell: (s) => <Mono>{s.slug}</Mono> },
            { header: "Origin", cell: (s) => <Mono>{s.upstream_base_url}</Mono> },
            { header: "Timeout", cell: (s) => <span className="tabular-nums">{s.timeout_ms} ms</span> },
            { header: "Status", cell: (s) => <StatusPill status={s.enabled ? "enabled" : "disabled"} /> },
          ]} />
        )}
      </Async>
    </>
  );
}

export function ServiceDetail({ id }: { id: string }) {
  const service = useResource(() => services.get(id), [id]);
  const endpoints = useResource(() => services.endpoints(id), [id]);
  const [editing, setEditing] = useState(false);
  const [selected, setSelected] = useState<Endpoint | null>(null);
  return (
    <Async resource={service}>
      {(s) => (
        <>
          <PageHeader back={{ to: "/services", label: "Services" }} title={<span className="flex items-center gap-2">{s.name} <StatusPill status={s.enabled ? "enabled" : "disabled"} /></span>}
            description={<>Gateway path prefix <Mono>/gateway/{s.slug}/</Mono> on the backend origin.</>}
            actions={<Button onClick={() => setEditing(true)}>Edit service</Button>} />
          <div className="grid gap-6 lg:grid-cols-3">
            <Card title="Service">
              <KeyValue items={[
                ["Slug", <Mono>{s.slug}</Mono>], ["Upstream origin", <Mono>{s.upstream_base_url}</Mono>],
                ["Authentication", <><Mono>{String(s.auth_config.type ?? "")}</Mono> <span className="text-xs text-zinc-500">(secret held by Warden; never shown)</span></>],
                ["Timeout", `${s.timeout_ms} ms`], ["Updated", dateTime(s.updated_at)],
              ]} />
              <p className="mt-3 text-xs text-zinc-500">The origin cannot be changed here. Warden only forwards to the configured MerchantHub origin.</p>
            </Card>
            <Card title="Endpoints" className="lg:col-span-2">
              <Async resource={endpoints} empty={(rows) => (rows.length ? null : <p className="text-sm text-zinc-500">No endpoints registered.</p>)}>
                {(rows) => (
                  <Table label="Endpoints" rows={rows} rowKey={(e) => e.id} columns={[
                    { header: "Method", cell: (e) => <Mono className="font-semibold">{e.method}</Mono> },
                    { header: "Path template", cell: (e) => <Mono>{e.path_template}</Mono> },
                    { header: "Operation", cell: (e) => <button type="button" className="font-mono text-xs text-indigo-300 hover:underline" onClick={() => setSelected(e)}>{e.operation_id}</button> },
                    { header: "Risk", cell: (e) => <Pill tone={RISK_TONE[e.risk_level] ?? "neutral"}>{e.risk_level}</Pill> },
                    { header: "Controls", cell: (e) => e.execution_control ? <Pill tone="info">{e.execution_control.requires_task ? "task required" : "controlled"}</Pill> : <span className="text-xs text-zinc-500">—</span> },
                    { header: "Status", cell: (e) => <StatusPill status={e.enabled ? "enabled" : "disabled"} /> },
                  ]} />
                )}
              </Async>
            </Card>
          </div>
          {editing && <ServiceEdit service={s} onClose={() => { setEditing(false); service.reload(); }} />}
          {selected && <EndpointPanel service={s} endpoint={selected} onClose={(changed) => { setSelected(null); if (changed) endpoints.reload(); }} />}
        </>
      )}
    </Async>
  );
}

function ServiceEdit({ service, onClose }: { service: Service; onClose: () => void }) {
  const { csrf_token } = useAdmin();
  const [name, setName] = useState(service.name);
  const [timeout, setTimeoutMs] = useState(String(service.timeout_ms));
  const [enabled, setEnabled] = useState(service.enabled);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const body: { name?: string; enabled?: boolean; timeout_ms?: number } = {};
      if (name.trim() !== service.name) body.name = name.trim();
      if (enabled !== service.enabled) body.enabled = enabled;
      if (Number(timeout) !== service.timeout_ms) body.timeout_ms = Number(timeout);
      if (Object.keys(body).length) await services.update(service.id, body, csrf_token);
      onClose();
    } catch (e) {
      setError(describe(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open title={`Edit ${service.name}`} onClose={onClose} footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={() => void save()} disabled={busy}>{busy ? "Saving…" : "Save"}</Button></>}>
      <Field label="Name" htmlFor="svc-name"><Input id="svc-name" maxLength={100} value={name} onChange={(e) => setName(e.target.value)} /></Field>
      <Field label="Timeout (ms, 100 to 10000)" htmlFor="svc-timeout"><Input id="svc-timeout" inputMode="numeric" value={timeout} onChange={(e) => setTimeoutMs(e.target.value.replace(/\D/g, ""))} /></Field>
      <Field label="Status" htmlFor="svc-enabled" hint="A disabled service answers every gateway request as not found.">
        <Select id="svc-enabled" value={enabled ? "1" : "0"} onChange={(e) => setEnabled(e.target.value === "1")}><option value="1">Enabled</option><option value="0">Disabled</option></Select>
      </Field>
      {error && <p role="alert" className="text-sm text-rose-300">{error}</p>}
    </Dialog>
  );
}

function EndpointPanel({ service, endpoint: e, onClose }: { service: Service; endpoint: Endpoint; onClose: (changed: boolean) => void }) {
  const { csrf_token } = useAdmin();
  const [risk, setRisk] = useState(e.risk_level);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const update = async (body: { enabled?: boolean; risk_level?: string }) => {
    setBusy(true);
    setError(null);
    try {
      await services.updateEndpoint(service.id, e.id, body, csrf_token);
      onClose(true);
    } catch (x) {
      setError(describe(x));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Dialog open title={`${e.method} ${e.path_template}`} onClose={() => onClose(false)} footer={<>
        <Button onClick={() => onClose(false)}>Close</Button>
        <Button variant={e.enabled ? "danger" : "primary"} onClick={() => setConfirm(true)} disabled={busy}>{e.enabled ? "Disable endpoint" : "Enable endpoint"}</Button>
        <Button variant="primary" disabled={busy || risk === e.risk_level} onClick={() => void update({ risk_level: risk })}>Save risk level</Button>
      </>}>
        <KeyValue items={[["Operation", <Mono>{e.operation_id}</Mono>], ["Status", <StatusPill status={e.enabled ? "enabled" : "disabled"} />]]} />
        <Field label="Risk level" htmlFor="ep-risk">
          <Select id="ep-risk" value={risk} onChange={(x) => setRisk(x.target.value)}>{["low", "medium", "high"].map((r) => <option key={r}>{r}</option>)}</Select>
        </Field>
        <div>
          <div className="mb-1 text-xs font-medium text-zinc-400">Request schema (read-only)</div>
          {e.request_schema ? <JsonBlock value={e.request_schema} /> : <p className="text-xs text-zinc-500">No body accepted.</p>}
        </div>
        <div>
          <div className="mb-1 text-xs font-medium text-zinc-400">Trusted resource context (read-only)</div>
          {e.resource_context ? <JsonBlock value={e.resource_context} /> : <p className="text-xs text-zinc-500">None: decisions do not depend on a resource.</p>}
        </div>
        <div>
          <div className="mb-1 text-xs font-medium text-zinc-400">Execution controls (read-only)</div>
          {e.execution_control ? (
            <KeyValue items={[
              ["Task required", e.execution_control.requires_task ? "yes" : "no"],
              ["Budget field", e.execution_control.budget_field ? <Mono>{e.execution_control.budget_field}</Mono> : "none"],
              ["No-effect statuses", <Mono>{e.execution_control.no_effect_statuses.join(", ") || "none"}</Mono>],
            ]} />
          ) : <p className="text-xs text-zinc-500">None.</p>}
        </div>
        <Notice tone="muted">Request schemas, resource contexts and execution controls cannot be changed after registration.</Notice>
        {error && <p role="alert" className="text-sm text-rose-300">{error}</p>}
      </Dialog>
      <ConfirmDialog open={confirm} title={e.enabled ? "Disable endpoint" : "Enable endpoint"} danger={e.enabled} busy={busy}
        confirmLabel={e.enabled ? "Disable" : "Enable"} onCancel={() => setConfirm(false)} onConfirm={() => void update({ enabled: !e.enabled })}
        body={<p>{e.enabled ? "Requests to this endpoint will be answered as not found." : "The endpoint becomes reachable again; policies still decide every request."}</p>} />
    </>
  );
}
