import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

TEST_SIGNING_KEY = Ed25519PrivateKey.generate()
TEST_VERIFY_KEY_B64 = base64.b64encode(TEST_SIGNING_KEY.public_key().public_bytes(
    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()

ENV_KEYS = [
    "APP_ENV", "LOG_LEVEL", "DOCS_ENABLED", "POSTGRES_USER", "POSTGRES_PASSWORD",
    "POSTGRES_DB", "POSTGRES_HOST", "POSTGRES_PORT", "MERCHANTHUB_BASE_URL", "MERCHANTHUB_SERVICE_CREDENTIAL", "MERCHANTHUB_IDENTITY_VERIFY_KEY",
    "ADMIN_ALLOWED_ORIGINS", "AGENT_CREDENTIAL_DEFAULT_TTL_SECONDS", "AGENT_CREDENTIAL_MAX_TTL_SECONDS",
]
VALID_ENV = {
    "APP_ENV": "development",
    "POSTGRES_USER": "warden",
    "POSTGRES_PASSWORD": "k3j9x-unit-test-value-not-a-placeholder",
    "POSTGRES_DB": "warden",
    "POSTGRES_HOST": "db.invalid",
    "POSTGRES_PORT": "5432",
    "MERCHANTHUB_BASE_URL": "http://merchant-hub:9000",
    "MERCHANTHUB_SERVICE_CREDENTIAL": "unit-test-service-credential-not-a-placeholder-0123456789",
    "MERCHANTHUB_IDENTITY_VERIFY_KEY": TEST_VERIFY_KEY_B64,
}


@pytest.fixture
def set_env(monkeypatch):
    """Replace the whole configuration environment with the given values."""

    def _apply(**overrides):
        for key in ENV_KEYS:
            monkeypatch.delenv(key, raising=False)
        values = {**VALID_ENV, **overrides}
        for key, value in values.items():
            if value is not None:
                monkeypatch.setenv(key, value)

    return _apply
