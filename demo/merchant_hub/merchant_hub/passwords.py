"""Customer password hashing with scrypt (standard library). Plaintext is never stored or logged."""

import base64
import hashlib
import hmac
import secrets

N, R, P, DKLEN = 2**14, 8, 1, 32
_PREFIX = "scrypt$16384$8$1$"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(32)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN)
    return _PREFIX + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


_DUMMY = hash_password("dummy-password-for-timing-equalization")


def verify_password(stored: str | None, password: str) -> bool:
    """Always performs one scrypt computation, so unknown accounts cost the same as wrong passwords."""
    candidate = stored if stored and stored.startswith(_PREFIX) else _DUMMY
    try:
        salt_b64, digest_b64 = candidate[len(_PREFIX):].split("$")
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(digest_b64)
    except ValueError:
        return False
    actual = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN)
    return hmac.compare_digest(actual, expected) and candidate is stored
