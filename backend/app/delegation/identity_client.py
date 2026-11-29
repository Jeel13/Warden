"""Calls from Warden to the trusted identity provider (MerchantHub) over the private network.

The customer's password is forwarded once to MerchantHub and never stored, logged or audited by Warden."""

import json
import uuid
from dataclasses import dataclass

from app.core.config import Settings
from app.core.urls import normalize_origin
from app.gateway.upstream import MAX_CONTEXT_BYTES, UpstreamClient, UpstreamInvalid, UpstreamNotSent, UpstreamUnknown
from app.services.paths import InvalidPath, render_template

ASSERTION_PATH = "/internal/identity/assertions"
ENTITLEMENTS_TEMPLATE = "/internal/context/customers/{subject}/entitlements"
TIMEOUT_SECONDS = 5.0


class IdentityUnavailable(Exception):
    pass


class IdentityRejected(Exception):
    pass


@dataclass(frozen=True)
class Entitlements:
    subject: str
    active: bool
    operations: frozenset[str]


class IdentityClient:
    def __init__(self, settings: Settings, upstream: UpstreamClient) -> None:
        self._settings = settings
        self._upstream = upstream
        self._origin = normalize_origin(settings.merchanthub_base_url)

    def _headers(self, request_id: uuid.UUID, body: bool) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._settings.merchanthub_service_credential.get_secret_value()}",
            "Accept": "application/json", "Accept-Encoding": "identity", "User-Agent": "warden-identity",
            "X-Warden-Request-Id": str(request_id),
        }
        if body:
            headers["Content-Type"] = "application/json"
        return headers

    async def request_assertion(
        self, *, username: str, password: str, purpose: str, consent_session_id: uuid.UUID | None, request_id: uuid.UUID
    ) -> str:
        payload = {"username": username, "password": password, "purpose": purpose}
        if consent_session_id is not None:
            payload["consent_session_id"] = str(consent_session_id)
        try:
            response = await self._upstream.request(
                "POST", self._origin + ASSERTION_PATH, self._headers(request_id, True), json.dumps(payload).encode(),
                timeout_seconds=TIMEOUT_SECONDS, max_bytes=MAX_CONTEXT_BYTES)
        except (UpstreamNotSent, UpstreamUnknown, UpstreamInvalid):
            raise IdentityUnavailable from None
        if response.status in (401, 422):
            raise IdentityRejected
        if response.status != 200:
            raise IdentityUnavailable
        data = json.loads(response.body)
        token = data.get("assertion") if isinstance(data, dict) else None
        if not isinstance(token, str):
            raise IdentityUnavailable
        return token

    async def entitlements(self, subject: str, request_id: uuid.UUID) -> Entitlements:
        """Current authoritative entitlements. Any failure raises IdentityUnavailable (callers fail closed)."""
        try:
            path = render_template(ENTITLEMENTS_TEMPLATE, {"subject": subject})
        except InvalidPath:
            raise IdentityUnavailable from None
        try:
            response = await self._upstream.request(
                "GET", self._origin + path, self._headers(request_id, False), None,
                timeout_seconds=TIMEOUT_SECONDS, max_bytes=MAX_CONTEXT_BYTES)
        except (UpstreamNotSent, UpstreamUnknown, UpstreamInvalid):
            raise IdentityUnavailable from None
        if response.status != 200:
            raise IdentityUnavailable
        data = json.loads(response.body)
        if (not isinstance(data, dict) or data.get("subject") != subject or data.get("status") not in ("active", "suspended")
                or type(data.get("operations")) is not list or any(type(o) is not str for o in data["operations"])):
            raise IdentityUnavailable  # malformed: fail closed
        return Entitlements(subject, data["status"] == "active", frozenset(data["operations"]))
