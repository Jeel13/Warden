import type { Decision, ExecutionStatus } from "../../types/api";
import { Pill, type Tone } from "./primitives";

export function DecisionPill({ decision }: { decision: Decision | null }) {
  if (decision === null) return <Pill tone="muted" title="Ended before an authorization decision">rejected</Pill>;
  const tone: Tone = decision === "ALLOW" ? "good" : decision === "DENY" ? "bad" : "warn";
  return <Pill tone={tone}>{decision}</Pill>;
}

const EXECUTION: Record<ExecutionStatus, [Tone, string, string]> = {
  not_dispatched: ["muted", "not dispatched", "Nothing was sent to the upstream service."],
  dispatching: ["warn", "dispatching", "Sent or about to be sent; no outcome recorded yet."],
  confirmed_response: ["neutral", "responded", "The upstream service answered."],
  failed_pre_dispatch: ["bad", "not sent", "Provably not sent (connection refused or similar)."],
  unknown: ["warn", "unknown outcome", "Sending began and no answer arrived. It may have executed."],
};

export function ExecutionPill({ status, upstream }: { status: ExecutionStatus; upstream?: number | null }) {
  const [tone, label, title] = EXECUTION[status];
  const t: Tone = status === "confirmed_response" && upstream != null ? (upstream < 300 ? "good" : "bad") : tone;
  return <Pill tone={t} title={title}>{label}{status === "confirmed_response" && upstream != null ? ` ${upstream}` : ""}</Pill>;
}

const LIFECYCLE: Record<string, Tone> = {
  active: "good", approved: "good", suspended: "warn", pending: "warn", revoked: "bad", rejected: "muted", expired: "muted",
  completed: "neutral", enabled: "good", disabled: "muted",
};

export function StatusPill({ status }: { status: string }) {
  return <Pill tone={LIFECYCLE[status] ?? "neutral"}>{status}</Pill>;
}
