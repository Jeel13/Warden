"""Validation of the original, undecoded request path. Pure.

Uses ASGI `raw_path` bytes, never the decoded path or framework path parameters. Anything unusual is
rejected rather than normalized."""

import re

from app.services.paths import InvalidPath, validate_request_path

PREFIX = "/gateway/"
MAX_RAW_PATH_BYTES = 640
_SLUG = re.compile(r"[a-z][a-z0-9-]{1,62}")


class GatewayPathError(ValueError):
    """`reason` is an internal label for logs and records. It is never returned to callers."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def parse_gateway_path(raw_path: object, root_path: object) -> tuple[str, str]:
    """Return (service_slug, endpoint_path) or raise GatewayPathError. Fails closed on missing input."""
    if root_path != "":
        raise GatewayPathError("root_path_not_empty")  # a mount prefix could shift every path comparison
    if type(raw_path) is not bytes:
        raise GatewayPathError("raw_path_unavailable")
    if len(raw_path) > MAX_RAW_PATH_BYTES:
        raise GatewayPathError("raw_path_too_long")
    try:
        text = raw_path.decode("ascii")
    except UnicodeDecodeError:
        raise GatewayPathError("non_ascii") from None
    if not text.startswith(PREFIX):
        raise GatewayPathError("prefix")
    slug, separator, tail = text[len(PREFIX):].partition("/")
    if not separator or not _SLUG.fullmatch(slug):
        raise GatewayPathError("service_slug")
    endpoint_path = "/" + tail
    try:
        validate_request_path(endpoint_path)  # rejects %, backslash, dots, empty segments, trailing slash, ...
    except InvalidPath:
        raise GatewayPathError("endpoint_path") from None
    return slug, endpoint_path
