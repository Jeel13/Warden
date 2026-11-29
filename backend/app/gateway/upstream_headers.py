"""Construction of upstream request headers from an allowlist. Pure.

Headers are built, not filtered: nothing from the incoming request is copied, so cookies, the agent's
Authorization header, hop-by-hop headers and any `X-Warden-*` header cannot reach the upstream."""

import hashlib
import re
import uuid

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_CLIENT_KEY = re.compile(r"[A-Za-z0-9_-]{16,64}")


class InvalidIdempotencyKey(ValueError):
    pass


def parse_client_idempotency_key(values: list[str]) -> str | None:
    if not values:
        return None
    if len(values) != 1 or not _CLIENT_KEY.fullmatch(values[0]):
        raise InvalidIdempotencyKey
    return values[0]


def derive_idempotency_key(organization_id: uuid.UUID, agent_id: uuid.UUID, client_key: str | None, request_id: uuid.UUID) -> str:
    """Stable per logical request: the agent's own key (namespaced by organization and agent so agents
    cannot collide with each other), otherwise the server request ID. 35 to 51 characters."""
    if client_key is not None:
        digest = hashlib.sha256(f"{organization_id}:{agent_id}:{client_key}".encode()).hexdigest()
        return "wk-" + digest[:48]
    return "wr-" + request_id.hex


def build_upstream_headers(
    *, service_credential: str, organization_id: uuid.UUID, agent_id: uuid.UUID, request_id: uuid.UUID,
    method: str, has_body: bool, idempotency_key: str | None, customer_id: str | None = None,
) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {service_credential}",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "User-Agent": "warden-gateway",
        "X-Warden-Agent-Id": str(agent_id),
        "X-Warden-Organization-Id": str(organization_id),
        "X-Warden-Request-Id": str(request_id),
    }
    if has_body:
        headers["Content-Type"] = "application/json"
    if customer_id is not None:  # only for verified delegated requests: the subject from the verified delegation
        headers["X-Warden-Customer-Id"] = customer_id
    if method in MUTATING_METHODS and idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers
