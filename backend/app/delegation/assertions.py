"""Verification of customer identity assertions (Ed25519-signed JWTs from the trusted issuer).

A minimal identity-federation step, not an OAuth or OIDC implementation. Replay protection (`jti`
uniqueness) is enforced by the caller in the database."""

import re
import time
import uuid
from dataclasses import dataclass

import jwt

from app.core.config import load_ed25519_public_key

ALGORITHM = "EdDSA"
LEEWAY_SECONDS = 30
MAX_LIFETIME_SECONDS = 120
_SUBJECT = re.compile(r"[a-z0-9_]{1,64}")
_JTI = re.compile(r"[A-Za-z0-9_-]{16,64}")


class AssertionInvalid(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class VerifiedIdentity:
    issuer: str
    subject: str
    jti: str
    expires_at: int


class AssertionVerifier:
    def __init__(self, *, verify_key_b64: str, issuer: str, audience: str) -> None:
        self._key = load_ed25519_public_key(verify_key_b64)
        self._issuer, self._audience = issuer, audience

    def verify(self, token: object, *, purpose: str, consent_session_id: uuid.UUID | None, now: float | None = None) -> VerifiedIdentity:
        if type(token) is not str or not 0 < len(token) <= 4096:
            raise AssertionInvalid("format")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AssertionInvalid("format") from None
        if header.get("alg") != ALGORITHM:  # explicit: never "none", never HMAC with a public key
            raise AssertionInvalid("algorithm")
        try:
            claims = jwt.decode(
                token, self._key, algorithms=[ALGORITHM], audience=self._audience, issuer=self._issuer,
                leeway=LEEWAY_SECONDS, options={"require": ["exp", "iat", "iss", "aud", "sub", "jti"]},
            )
        except jwt.ExpiredSignatureError:
            raise AssertionInvalid("expired") from None
        except jwt.ImmatureSignatureError:
            raise AssertionInvalid("lifetime") from None
        except jwt.InvalidAudienceError:
            raise AssertionInvalid("audience") from None
        except jwt.InvalidIssuerError:
            raise AssertionInvalid("issuer") from None
        except jwt.PyJWTError:
            raise AssertionInvalid("signature_or_claims") from None
        current = time.time() if now is None else now
        iat, exp = claims["iat"], claims["exp"]
        if type(iat) is not int or type(exp) is not int or iat > current + LEEWAY_SECONDS or exp - iat > MAX_LIFETIME_SECONDS:
            raise AssertionInvalid("lifetime")
        subject, jti = claims["sub"], claims["jti"]
        if type(subject) is not str or not _SUBJECT.fullmatch(subject) or type(jti) is not str or not _JTI.fullmatch(jti):
            raise AssertionInvalid("subject_or_jti")
        if claims.get("purpose") != purpose:
            raise AssertionInvalid("purpose")
        expected_cs = str(consent_session_id) if consent_session_id is not None else None
        if claims.get("cs") != expected_cs:  # bound to exactly this consent session (or none for management)
            raise AssertionInvalid("consent_binding")
        return VerifiedIdentity(self._issuer, subject, jti, exp)
