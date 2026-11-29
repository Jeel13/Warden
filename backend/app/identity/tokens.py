"""Opaque token generation and hashing. Only SHA-256 hashes are ever stored."""

import hashlib
import hmac
import re
import secrets

SESSION_PREFIX = "wds_"
AGENT_PREFIX = "wda_"
_TOKEN_BYTES = 32  # 256 bits
_BODY = r"[A-Za-z0-9_-]{43}"  # token_urlsafe(32) is always 43 characters
CUSTOMER_SESSION_PREFIX = "wcs_"
CODE_PREFIX = "wdc_"
SESSION_TOKEN = re.compile(re.escape(SESSION_PREFIX) + _BODY)
CUSTOMER_SESSION_TOKEN = re.compile(re.escape(CUSTOMER_SESSION_PREFIX) + _BODY)
CODE_TOKEN = re.compile(re.escape(CODE_PREFIX) + _BODY)
AGENT_TOKEN = re.compile(re.escape(AGENT_PREFIX) + _BODY)


def new_session_token() -> str:
    return SESSION_PREFIX + secrets.token_urlsafe(_TOKEN_BYTES)


def new_agent_token() -> str:
    return AGENT_PREFIX + secrets.token_urlsafe(_TOKEN_BYTES)


def new_customer_session_token() -> str:
    return CUSTOMER_SESSION_PREFIX + secrets.token_urlsafe(_TOKEN_BYTES)


def new_authorization_code() -> str:
    return CODE_PREFIX + secrets.token_urlsafe(_TOKEN_BYTES)


def customer_csrf_token_for(session_token: str) -> str:
    return hashlib.sha256(("warden-customer-csrf:" + session_token).encode()).hexdigest()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii", "strict")).hexdigest()


def csrf_token_for(session_token: str) -> str:
    """Derived, never stored. A database read reveals only sha256(session_token), not this value."""
    return hashlib.sha256(("warden-csrf:" + session_token).encode()).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())
