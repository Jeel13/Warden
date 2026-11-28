import re

import pytest

from app.identity.admin_auth import COOKIE_NAME, PRODUCTION_COOKIE_NAME, cookie_attributes, cookie_name
from app.identity.passwords import hash_password, verify_password
from app.identity.ratelimit import LoginRateLimiter
from app.identity.tokens import (
    AGENT_TOKEN, SESSION_TOKEN, constant_time_equals, csrf_token_for, hash_token, new_agent_token, new_session_token,
)


def test_passwords_use_argon2id_and_verify():
    stored = hash_password("correct horse battery staple")
    assert stored.startswith("$argon2id$")
    assert "correct horse" not in stored
    assert verify_password(stored, "correct horse battery staple")
    assert not verify_password(stored, "correct horse battery stapl")
    assert not verify_password(stored, "")
    assert hash_password("same") != hash_password("same")  # salted


def test_missing_account_never_verifies_but_still_does_the_work():
    assert verify_password(None, "anything-at-all-123") is False
    assert verify_password("not-a-valid-hash", "x") is False


def test_tokens_are_distinct_prefixed_and_256_bit():
    s, a = new_session_token(), new_agent_token()
    assert s.startswith("wds_") and a.startswith("wda_")
    assert SESSION_TOKEN.fullmatch(s) and AGENT_TOKEN.fullmatch(a)
    assert not SESSION_TOKEN.fullmatch(a) and not AGENT_TOKEN.fullmatch(s)
    assert len(s) - 4 == 43 and len(a) - 4 == 43  # 32 random bytes in base64url
    assert len({new_agent_token() for _ in range(200)}) == 200


def test_hash_is_sha256_hex_and_csrf_is_derived_not_the_hash():
    token = new_session_token()
    h = hash_token(token)
    assert re.fullmatch(r"[0-9a-f]{64}", h)
    assert csrf_token_for(token) != h and csrf_token_for(token) != token
    assert csrf_token_for(token) == csrf_token_for(token)
    assert csrf_token_for(token) != csrf_token_for(new_session_token())
    assert constant_time_equals("abc", "abc") and not constant_time_equals("abc", "abd")


def test_cookie_attributes_by_environment():
    dev, prod = cookie_attributes(False), cookie_attributes(True)
    for attrs in (dev, prod):
        assert attrs["httponly"] is True and attrs["samesite"] == "strict" and attrs["path"] == "/"
        assert attrs["max_age"] == 8 * 3600
    assert dev["secure"] is False and prod["secure"] is True
    assert cookie_name(False) == COOKIE_NAME and cookie_name(True) == PRODUCTION_COOKIE_NAME
    assert PRODUCTION_COOKIE_NAME.startswith("__Host-")


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def test_limiter_locks_pair_and_recovers_after_the_window():
    clock = Clock()
    limiter = LoginRateLimiter(clock)
    for _ in range(5):
        assert limiter.retry_after("1.1.1.1", "admin") is None
        limiter.record_failure("1.1.1.1", "admin")
    wait = limiter.retry_after("1.1.1.1", "Admin ")  # normalized username
    assert wait is not None and 0 < wait <= 15 * 60
    assert limiter.retry_after("2.2.2.2", "admin") is None  # another address is not locked out
    clock.now += 15 * 60 + 1
    assert limiter.retry_after("1.1.1.1", "admin") is None


def test_limiter_address_limit_and_unknown_users_count():
    limiter = LoginRateLimiter(Clock())
    for i in range(20):
        assert limiter.retry_after("9.9.9.9", f"user{i}") is None
        limiter.record_failure("9.9.9.9", f"user{i}")  # different, unknown usernames
    assert limiter.retry_after("9.9.9.9", "another") is not None


def test_limiter_memory_is_bounded_and_success_clears_pair():
    limiter = LoginRateLimiter(Clock(), max_keys=50)
    for i in range(1000):
        limiter.record_failure(f"10.0.{i // 256}.{i % 256}", f"user{i}")
    assert len(limiter) <= 50
    limiter = LoginRateLimiter(Clock())
    for _ in range(4):
        limiter.record_failure("1.1.1.1", "admin")
    limiter.record_success("1.1.1.1", "admin")
    limiter.record_failure("1.1.1.1", "admin")
    assert limiter.retry_after("1.1.1.1", "admin") is None
