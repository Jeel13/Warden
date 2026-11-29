import pytest

ENV_KEYS = [
    "APP_ENV", "LOG_LEVEL", "DOCS_ENABLED", "POSTGRES_USER", "POSTGRES_PASSWORD",
    "POSTGRES_DB", "POSTGRES_HOST", "POSTGRES_PORT", "MERCHANTHUB_BASE_URL", "MERCHANTHUB_SERVICE_CREDENTIAL",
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
