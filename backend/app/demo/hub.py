"""Warden's calls to MerchantHub's per-session fixture routes (private network, service credential)."""
import json
import uuid
from app.core.config import Settings
from app.core.urls import normalize_origin
from app.gateway.upstream import MAX_CONTEXT_BYTES, UpstreamClient, UpstreamInvalid, UpstreamNotSent, UpstreamUnknown

TIMEOUT_SECONDS = 10.0


class HubUnavailable(Exception):
    pass


class DemoHubClient:
    def __init__(self, settings: Settings, upstream: UpstreamClient) -> None:
        self._settings, self._upstream = settings, upstream
        self._origin = normalize_origin(settings.merchanthub_base_url)

    async def _post(self, path: str, request_id: uuid.UUID) -> tuple[int, dict]:
        headers = {"Authorization": f"Bearer {self._settings.merchanthub_service_credential.get_secret_value()}",
                   "Accept": "application/json", "Accept-Encoding": "identity", "User-Agent": "warden-demo",
                   "X-Warden-Request-Id": str(request_id)}
        try:
            response = await self._upstream.request("POST", self._origin + path, headers, None,
                                                    timeout_seconds=TIMEOUT_SECONDS, max_bytes=MAX_CONTEXT_BYTES)
        except (UpstreamNotSent, UpstreamUnknown, UpstreamInvalid):
            raise HubUnavailable from None
        try:
            return response.status, json.loads(response.body)
        except ValueError:
            raise HubUnavailable from None

    async def create_fixtures(self, prefix: str, request_id: uuid.UUID) -> dict:
        status, body = await self._post(f"/internal/demo-fixtures/{prefix}", request_id)
        if status != 201:
            raise HubUnavailable
        return body

    async def suspend_fixtures(self, prefix: str, request_id: uuid.UUID) -> None:
        status, _ = await self._post(f"/internal/demo-fixtures/{prefix}/suspend", request_id)
        if status != 200:
            raise HubUnavailable
