"""The bounded authorization trace of one gateway request. Pure: no I/O.

The pipeline records a stage only at a point it actually reaches. A failure marks exactly one stage, chosen
by its reason code or, for reasons without a mapping, by the stage in progress. Statuses recorded for later
stages are removed on failure. Nothing here decides anything: the evaluator and pipeline are unchanged."""
from typing import Any

STAGES = ("authentication", "organization", "resolution", "validation", "delegation", "entitlement", "resource",
          "task", "policy", "budget", "approval", "dispatch")
STORED = frozenset({"passed", "failed", "review", "pending", "not_applicable", "unknown"})
STOPPING = frozenset({"failed", "pending", "review"})
VERSION = 1

_EXACT = {
    "boundary_agent_scope": "authentication",
    "boundary_organization": "organization",
    "service_not_found": "resolution", "service_disabled": "resolution", "operation_not_found": "resolution",
    "endpoint_disabled": "resolution", "method_not_allowed": "resolution", "invalid_method": "resolution",
    "resolution_unavailable": "resolution", "control_unavailable": "resolution", "endpoint_changed": "resolution",
    "query_not_supported": "validation", "content_type": "validation", "body_too_large": "validation",
    "body_not_allowed": "validation", "body_json": "validation", "schema_changed": "validation",
    "budget_amount": "validation",
    "delegation_required": "delegation", "delegation_scope": "delegation",
    "boundary_customer_entitlement": "entitlement", "entitlement_unavailable": "entitlement",
    "context_unavailable": "resource", "context_invalid": "resource", "resource_unavailable": "resource",
    "resource_not_owned": "resource", "destination_not_allowed": "resource",
    "task_required": "task", "task_scope": "task",
    "explicit_deny": "policy", "no_matching_allow": "policy", "no_applicable_policy": "policy",
    "invalid_context": "policy", "evaluation_error": "policy", "boundary_missing": "policy", "policy_unavailable": "policy",
    "amount_limit_exceeded": "budget", "task_operations_exhausted": "budget", "authority_changed": "budget",
    "idempotency": "budget",
    "policy_changed": "approval", "review_changed": "approval", "approval_expired": "approval",
    "already_decided": "approval", "claim_failed": "approval",
}
_PREFIXES = (("idempotency_key", "validation"), ("body", "validation"), ("budget_", "budget"))


def stage_for_reason(reason_code: str | None) -> str | None:
    if not reason_code:
        return None
    if reason_code in _EXACT:
        return _EXACT[reason_code]
    for prefix, stage in _PREFIXES:
        if reason_code.startswith(prefix):
            return stage
    return None


class Trace:
    def __init__(self) -> None:
        self._stages: dict[str, str] = {}
        self.current = "authentication"

    def mark(self, stage: str, status: str) -> None:
        assert stage in STAGES and status in STORED, (stage, status)
        self._stages[stage] = status

    def at(self, stage: str) -> None:
        assert stage in STAGES, stage
        self.current = stage

    def get(self, stage: str) -> str | None:
        return self._stages.get(stage)

    def fail(self, reason_code: str | None) -> None:
        stage = stage_for_reason(reason_code) or self.current
        index = STAGES.index(stage)
        for later in STAGES[index + 1:]:
            if self._stages.get(later) != "not_applicable":  # applicability is known up front and stays true
                self._stages.pop(later, None)
        self._stages[stage] = "failed"

    def value(self) -> dict[str, Any]:
        return {"v": VERSION, "stages": {s: self._stages[s] for s in STAGES if s in self._stages}}


def explain(stored: dict[str, Any] | None) -> dict[str, Any]:
    """The display form. Unrecorded stages after a stopping point are not_reached; other unrecorded ones are unknown."""
    if not isinstance(stored, dict) or not isinstance(stored.get("stages"), dict):
        return {"available": False, "stages": []}
    recorded = {k: v for k, v in stored["stages"].items() if k in STAGES and v in STORED}
    stages, stopped = [], False
    for stage in STAGES:
        status = recorded.get(stage)
        if status is None:
            status = "not_reached" if stopped else "unknown"
        elif status in STOPPING:
            stages.append({"stage": stage, "status": status, "recorded": True})
            stopped = True
            continue
        stages.append({"stage": stage, "status": status, "recorded": stage in recorded})
    return {"available": True, "version": stored.get("v"), "stages": stages}
