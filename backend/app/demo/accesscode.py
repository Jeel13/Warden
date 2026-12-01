"""Access codes are stored only as scrypt hashes: scrypt$<n>$<r>$<p>$<salt b64>$<hash b64>."""
import base64
import hashlib
import hmac
import secrets

N, R, P, DKLEN = 2 ** 14, 8, 1, 32
MIN_LENGTH, MAX_LENGTH = 8, 128


def hash_code(code: str) -> str:
    if not isinstance(code, str) or not MIN_LENGTH <= len(code) <= MAX_LENGTH:
        raise ValueError(f"the access code must be {MIN_LENGTH} to {MAX_LENGTH} characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(code.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN)
    return f"scrypt${N}${R}${P}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


_DUMMY = None


def verify_code(stored: str | None, code: str) -> bool:
    """Always performs one scrypt derivation, so a missing hash costs the same as a wrong code."""
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_code("dummy-access-code")
    candidate = code if isinstance(code, str) and len(code) <= MAX_LENGTH else ""
    try:
        _, n, r, p, salt, digest = (stored or _DUMMY).split("$")
        derived = hashlib.scrypt(candidate.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                                 dklen=len(base64.b64decode(digest)))
        return stored is not None and hmac.compare_digest(derived, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False
