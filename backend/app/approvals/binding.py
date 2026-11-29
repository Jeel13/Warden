"""Deterministic binding of an approval to the exact stored request and authority. Pure."""

import hashlib
import json
from typing import Any

BOUND_FIELDS = ("organization_id", "agent_id", "credential_id", "delegation_id", "task_grant_id", "service_id",
                "endpoint_id", "operation_id", "http_method", "request", "idempotency_scope", "policy_snapshot",
                "review_requirements")


def binding_hash(values: dict[str, Any]) -> str:
    payload = {k: (str(values[k]) if values[k] is not None and k.endswith("_id") else values[k]) for k in BOUND_FIELDS}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def binding_values(row) -> dict[str, Any]:
    return {k: getattr(row, k) for k in BOUND_FIELDS}
