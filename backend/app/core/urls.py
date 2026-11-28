"""Upstream origin normalization. Used by settings and the registry."""

import re
from urllib.parse import urlsplit

_FORBIDDEN = re.compile(r"[\s\\\x00-\x1f\x7f]")
_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")


class InvalidOrigin(ValueError):
    pass


def normalize_origin(url: str) -> str:
    """Return `scheme://host[:port]` or raise InvalidOrigin.

    Accepts only an origin: no userinfo, path (other than `/`), query or fragment.
    """
    if not isinstance(url, str) or not url or len(url) > 255 or _FORBIDDEN.search(url):
        raise InvalidOrigin("invalid origin")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise InvalidOrigin("invalid origin") from None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme not in ("http", "https") or not host or not _HOST.fullmatch(host):
        raise InvalidOrigin("invalid origin")
    if parts.username is not None or parts.password is not None:
        raise InvalidOrigin("invalid origin")
    if parts.path not in ("", "/") or parts.query or parts.fragment or "?" in url or "#" in url:
        raise InvalidOrigin("invalid origin")
    if port is not None and port == {"http": 80, "https": 443}[scheme]:
        port = None
    return f"{scheme}://{host}" + (f":{port}" if port is not None else "")
