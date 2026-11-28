"""Service-credential enforcement and access logging (pure ASGI)."""

import hmac
import json
import logging
import re
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("merchant_hub.request")
CUSTOMER_HEADER = b"x-warden-customer-id"
_CUSTOMER_ID = re.compile(r"[a-z0-9_]{1,64}")


async def _json_response(send: Send, status: int, code: str, message: str) -> None:
    body = json.dumps({"error": {"code": code, "message": message}}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    if status == 401:
        headers.append((b"www-authenticate", b"Bearer"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class CredentialMiddleware:
    """Everything except `GET /health` requires the service credential, including unknown paths.

    The delegated-identity header is read only after the credential check succeeds, so an
    unauthenticated caller can never influence identity.
    """

    def __init__(self, app: ASGIApp, credential: str) -> None:
        self.app = app
        self._credential = credential.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["method"] == "GET" and scope["path"] == "/health":
            await self.app(scope, receive, send)
            return

        auth = [v for k, v in scope["headers"] if k == b"authorization"]
        token = b""
        if len(auth) == 1:
            scheme, _, value = auth[0].partition(b" ")
            if scheme.lower() == b"bearer":
                token = value
        # Compare in constant time. An absent token compares against the real one and fails.
        if not (hmac.compare_digest(token, self._credential) and len(auth) == 1):
            await _json_response(send, 401, "unauthorized", "Authentication required.")
            return

        identities = [v for k, v in scope["headers"] if k == CUSTOMER_HEADER]
        customer_id = None
        if identities:
            try:
                value = identities[0].decode("ascii")
            except UnicodeDecodeError:
                value = ""
            if len(identities) != 1 or not _CUSTOMER_ID.fullmatch(value):
                await _json_response(send, 400, "invalid_identity", "Invalid identity header.")
                return
            customer_id = value
        scope.setdefault("state", {})["customer_id"] = customer_id
        await self.app(scope, receive, send)


class AccessLogMiddleware:
    """Logs method, path, status and duration. Never headers, query strings or bodies."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started, status = time.perf_counter(), 500

        async def wrapped(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        finally:
            logger.info(
                "request %s %s %s %.1fms", scope["method"], scope["path"], status,
                (time.perf_counter() - started) * 1000,
            )
