"""The one HTTP client used to reach the protected upstream.

Redirects are never followed, the process environment (proxies, certificates) is never consulted, every
phase is time-bounded, and bodies are read with a size cap. Failures are classified by what is known
about the request: nothing sent (`UpstreamNotSent`), sending began and the result is unknown
(`UpstreamUnknown`), or a response arrived but is unacceptable (`UpstreamInvalid`). A timeout is never
reported as proof that the operation did not run. Requests are never retried."""

import asyncio
from dataclasses import dataclass

import httpx

from app.policies.strictjson import StrictJsonError, loads_strict

CONNECT_TIMEOUT_SECONDS = 2.0
POOL_TIMEOUT_SECONDS = 2.0
WALL_CLOCK_SLACK_SECONDS = 2.0
MAX_RESPONSE_BYTES = 64 * 1024
MAX_CONTEXT_BYTES = 16 * 1024
EMPTY_BODY_STATUSES = frozenset({204, 205})


@dataclass(frozen=True)
class UpstreamResponse:
    status: int
    body: bytes


class UpstreamNotSent(Exception):
    """The request provably never left: safe to report as not executed."""


class UpstreamUnknown(Exception):
    """Sending began and the outcome is not known. The operation may or may not have run."""


class UpstreamInvalid(Exception):
    """A response was received (so the operation was processed) but must not be passed on."""

    def __init__(self, status: int | None, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class UpstreamClient:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,  # never inherit HTTP(S)_PROXY, SSL_CERT_FILE, netrc, ...
            timeout=httpx.Timeout(connect=CONNECT_TIMEOUT_SECONDS, read=5.0, write=5.0, pool=POOL_TIMEOUT_SECONDS),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self, method: str, url: str, headers: dict[str, str], content: bytes | None, *, timeout_seconds: float,
        max_bytes: int = MAX_RESPONSE_BYTES,
    ) -> UpstreamResponse:
        timeout = httpx.Timeout(
            connect=min(CONNECT_TIMEOUT_SECONDS, timeout_seconds), read=timeout_seconds, write=timeout_seconds,
            pool=POOL_TIMEOUT_SECONDS,
        )
        try:
            async with asyncio.timeout(timeout_seconds + WALL_CLOCK_SLACK_SECONDS):
                async with self._client.stream(method, url, headers=headers, content=content, timeout=timeout) as response:
                    status = response.status_code
                    if 300 <= status < 400:
                        raise UpstreamInvalid(status, "redirect")  # never followed, never passed on
                    encoding = response.headers.get("content-encoding", "identity").lower()
                    if encoding != "identity":
                        raise UpstreamInvalid(status, "content_encoding")
                    declared = response.headers.get("content-length")
                    if declared is not None and declared.isdigit() and int(declared) > max_bytes:
                        raise UpstreamInvalid(status, "too_large")
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_raw():
                        size += len(chunk)
                        if size > max_bytes:
                            raise UpstreamInvalid(status, "too_large")
                        chunks.append(chunk)
                    media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
        except UpstreamInvalid:
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise UpstreamNotSent from None
        except Exception as exc:  # read/write timeouts, resets, protocol errors, wall-clock timeout
            raise UpstreamUnknown(type(exc).__name__) from None

        body = b"".join(chunks)
        if not body and status in EMPTY_BODY_STATUSES:
            return UpstreamResponse(status, body)
        if media_type != "application/json":
            raise UpstreamInvalid(status, "content_type")
        try:
            loads_strict(body)
        except StrictJsonError:
            raise UpstreamInvalid(status, "json") from None
        return UpstreamResponse(status, body)
