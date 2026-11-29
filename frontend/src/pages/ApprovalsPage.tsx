import { useCallback, useEffect, useRef, useState } from "react";
import { ApprovalApiError, PAGE_SIZE, decideApproval, getApproval, listApprovals } from "../api/approvals";
import { APPROVAL_STATUSES, type Approval, type ApprovalStatus } from "../types/approvals";

const ERRORS: Record<string, string> = {
  invalid_transition: "This approval has already been decided or is no longer pending.",
  csrf_failed: "Your session token is stale. Reload the page and try again.",
  not_found: "This approval does not exist in your organization.",
  unauthorized: "Your session has ended. Sign in again.",
  dependency_unavailable: "Warden could not complete the request. Nothing was executed; try again.",
};

function explain(error: unknown): string {
  if (error instanceof ApprovalApiError) return (error.code && ERRORS[error.code]) || `Request failed (${error.status}).`;
  return "Warden is unreachable.";
}

function money(body: Record<string, unknown> | null): string | null {
  if (!body || typeof body.amount_cents !== "number") return null;
  const currency = typeof body.currency === "string" ? body.currency : "";
  return `${(body.amount_cents / 100).toFixed(2)} ${currency}`.trim();
}

const STATUS_STYLE: Record<ApprovalStatus, string> = {
  pending: "bg-amber-100 text-amber-900",
  executing: "bg-sky-100 text-sky-900",
  executed: "bg-emerald-100 text-emerald-900",
  rejected: "bg-slate-200 text-slate-800",
  expired: "bg-slate-200 text-slate-800",
  invalidated: "bg-orange-100 text-orange-900",
  failed: "bg-red-100 text-red-900",
  unknown: "bg-red-100 text-red-900",
};

function Badge({ status }: { status: ApprovalStatus }) {
  return <span className={`rounded px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[status]}`}>{status}</span>;
}

export function ApprovalsPage({ csrf, onChanged }: { csrf: string; onChanged: () => void }) {
  const [filter, setFilter] = useState<ApprovalStatus | null>("pending");
  const [offset, setOffset] = useState(0);
  const [items, setItems] = useState<Approval[] | null>(null);
  const [selected, setSelected] = useState<Approval | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      setItems(await listApprovals(filter, offset));
      setError(null);
    } catch (e) {
      setError(explain(e));
    }
  }, [filter, offset]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const open = async (id: string) => {
    try {
      setSelected(await getApproval(id));
    } catch (e) {
      setError(explain(e));
    }
  };

  return (
    <div className="grid gap-6 md:grid-cols-2">
      <section aria-label="Approvals" className="space-y-3">
        <div className="flex items-center gap-2">
          <label htmlFor="approval-status" className="text-sm text-slate-700">
            Status
          </label>
          <select
            id="approval-status"
            value={filter ?? ""}
            onChange={(e) => {
              setFilter((e.target.value || null) as ApprovalStatus | null);
              setOffset(0);
            }}
            className="rounded border border-slate-300 px-2 py-1 text-sm"
          >
            <option value="">all</option>
            {APPROVAL_STATUSES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <button type="button" onClick={() => void refresh()} className="rounded border border-slate-300 px-2 py-1 text-sm">
            Refresh
          </button>
        </div>
        {error && (
          <p role="alert" className="rounded border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-900">
            {error}
          </p>
        )}
        {items === null ? (
          <p className="text-sm text-slate-600">Loading…</p>
        ) : items.length === 0 ? (
          <p className="text-sm text-slate-600">No approvals.</p>
        ) : (
          <ul className="divide-y divide-slate-200 rounded border border-slate-200 bg-white">
            {items.map((a) => (
              <li key={a.id}>
                <button
                  type="button"
                  onClick={() => void open(a.id)}
                  className={`flex w-full items-center justify-between px-3 py-2 text-left text-sm hover:bg-slate-50 ${
                    selected?.id === a.id ? "bg-slate-100" : ""
                  }`}
                >
                  <span>
                    <span className="font-medium">{a.operation_id}</span> · {a.agent.name}
                    {money(a.body) && <span className="text-slate-600"> · {money(a.body)}</span>}
                  </span>
                  <Badge status={a.status} />
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="flex gap-2 text-sm">
          <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            className="rounded border border-slate-300 px-2 py-1 disabled:opacity-40">
            Previous
          </button>
          <button type="button" disabled={!items || items.length < PAGE_SIZE} onClick={() => setOffset(offset + PAGE_SIZE)}
            className="rounded border border-slate-300 px-2 py-1 disabled:opacity-40">
            Next
          </button>
        </div>
      </section>
      {selected && (
        <ApprovalDetail
          key={selected.id}
          approval={selected}
          csrf={csrf}
          onDecided={(updated) => {
            setSelected(updated);
            void refresh();
            onChanged();
          }}
        />
      )}
    </div>
  );
}

function ApprovalDetail({ approval: a, csrf, onDecided }: { approval: Approval; csrf: string; onDecided: (a: Approval) => void }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submitting = useRef(false); // synchronous guard against double clicks before the re-render
  const amount = money(a.body);

  const decide = async (approve: boolean) => {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError(null);
    try {
      onDecided(await decideApproval(a.id, approve, csrf, note));
    } catch (e) {
      setError(explain(e));
      try {
        onDecided(await getApproval(a.id)); // show the current state, whatever happened
      } catch {
        /* keep the previous view */
      }
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  };

  return (
    <section aria-label="Approval details" className="space-y-3 rounded border border-slate-200 bg-white p-4 text-sm">
      <div className="flex items-center justify-between">
        <h2 className="text-base font-semibold">{a.operation_id}</h2>
        <Badge status={a.status} />
      </div>
      {amount && (
        <p className="text-lg font-semibold" aria-label="Refund amount">
          {amount}
        </p>
      )}
      <dl className="grid grid-cols-3 gap-x-2 gap-y-1">
        <dt className="text-slate-500">Agent</dt>
        <dd className="col-span-2">{a.agent.name} ({a.agent.agent_type})</dd>
        <dt className="text-slate-500">Request</dt>
        <dd className="col-span-2 font-mono text-xs">
          {a.method} {a.service.slug} {Object.entries(a.path_params).map(([k, v]) => `${k}=${v}`).join(" ")}
        </dd>
        <dt className="text-slate-500">Body</dt>
        <dd className="col-span-2 font-mono text-xs break-all">{a.body ? JSON.stringify(a.body) : "none"}</dd>
        <dt className="text-slate-500">Review rules</dt>
        <dd className="col-span-2">{a.review_requirements.map((r) => r.rule_id).join(", ") || "none"}</dd>
        {a.task_grant_id && (
          <>
            <dt className="text-slate-500">Task</dt>
            <dd className="col-span-2 font-mono text-xs">{a.task_grant_id}</dd>
          </>
        )}
        <dt className="text-slate-500">Expires</dt>
        <dd className="col-span-2">{new Date(a.expires_at).toLocaleString()}</dd>
        {a.status_reason && (
          <>
            <dt className="text-slate-500">Reason</dt>
            <dd className="col-span-2">{a.status_reason}</dd>
          </>
        )}
        {a.execution_status && (
          <>
            <dt className="text-slate-500">Execution</dt>
            <dd className="col-span-2">
              {a.execution_status}
              {a.upstream_status !== null && ` (upstream ${a.upstream_status})`}
            </dd>
          </>
        )}
        {a.decision_note && (
          <>
            <dt className="text-slate-500">Note</dt>
            <dd className="col-span-2">{a.decision_note}</dd>
          </>
        )}
      </dl>
      {a.status === "unknown" && (
        <p className="rounded border border-red-200 bg-red-50 px-3 py-2 text-red-900">
          The upstream outcome is unknown. Check MerchantHub before acting; Warden will not retry this request.
        </p>
      )}
      {a.status === "pending" && (
        <div className="space-y-2 border-t border-slate-200 pt-3">
          <p className="rounded border border-sky-200 bg-sky-50 px-3 py-2 text-sky-900">
            This is a snapshot from when the agent asked. On approval Warden re-checks the agent, delegation, task,
            policies, customer entitlements and budgets, and executes exactly this request only if it is still allowed.
          </p>
          <label htmlFor="approval-note" className="block text-slate-700">
            Note (optional)
          </label>
          <textarea
            id="approval-note"
            maxLength={500}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            className="w-full rounded border border-slate-300 px-2 py-1"
            rows={2}
          />
          <div className="flex gap-2">
            <button type="button" disabled={busy} onClick={() => void decide(true)}
              className="rounded bg-emerald-700 px-3 py-1 font-medium text-white disabled:opacity-50">
              {busy ? "Working…" : "Approve and execute"}
            </button>
            <button type="button" disabled={busy} onClick={() => void decide(false)}
              className="rounded border border-slate-300 px-3 py-1 disabled:opacity-50">
              Reject
            </button>
          </div>
        </div>
      )}
      {error && (
        <p role="alert" className="rounded border border-red-200 bg-red-50 px-3 py-2 text-red-900">
          {error}
        </p>
      )}
    </section>
  );
}
