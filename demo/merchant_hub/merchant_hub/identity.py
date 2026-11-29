"""Customer identity assertions: short-lived Ed25519-signed JWTs for Warden.

The signing key is dedicated to identity and separate from the service credential. Warden holds only the
public key. This is a minimal demonstration of identity federation, not an OAuth or OIDC implementation."""

import time
import uuid

import jwt

from merchant_hub.config import Settings, load_signing_key

ASSERTION_LIFETIME_SECONDS = 60
ALGORITHM = "EdDSA"


def entitled_operations(status: str, refunds_enabled: bool) -> list[str]:
    """MerchantHub's authoritative list of operations a customer may currently delegate."""
    if status != "active":
        return []
    operations = ["customers.read", "orders.read", "orders.tracking", "products.read"]
    if refunds_enabled:
        operations.append("orders.refund")
    return sorted(operations)


class AssertionSigner:
    def __init__(self, settings: Settings) -> None:
        self._key = load_signing_key(settings.merchanthub_identity_signing_key.get_secret_value())
        self._issuer = settings.identity_issuer
        self._audience = settings.identity_audience

    def sign(self, subject: str, purpose: str, consent_session_id: str | None) -> str:
        now = int(time.time())
        claims = {
            "iss": self._issuer, "aud": self._audience, "sub": subject, "iat": now,
            "exp": now + ASSERTION_LIFETIME_SECONDS, "jti": uuid.uuid4().hex, "purpose": purpose,
        }
        if consent_session_id is not None:
            claims["cs"] = consent_session_id
        return jwt.encode(claims, self._key, algorithm=ALGORITHM)
