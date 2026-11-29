"""MerchantHub settings. Fails fast on missing, blank, placeholder or short secrets, without printing values."""

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

PLACEHOLDERS = frozenset({"password", "changeme", "secret", "postgres", "admin", "test", "example"})
MIN_CREDENTIAL_LENGTH = 32


def load_signing_key(value: str):
    """Decode a base64-encoded PEM Ed25519 private key. Raises ValueError without echoing the value."""
    import base64
    import binascii

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    try:
        key = load_pem_private_key(base64.b64decode(value, validate=True), password=None)
    except (ValueError, TypeError, binascii.Error):
        raise ValueError("must be a base64-encoded PEM Ed25519 private key") from None
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("must be a base64-encoded PEM Ed25519 private key")
    return key


class ConfigurationError(RuntimeError):
    pass


def is_placeholder(value: str) -> bool:
    v = value.strip().lower()
    return v in PLACEHOLDERS or "changeme" in v.replace("_", "").replace("-", "")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    log_level: str = "INFO"
    postgres_host: str = Field(min_length=1)
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    merchanthub_db_name: str = Field(min_length=1)
    merchanthub_db_user: str = Field(min_length=1)
    merchanthub_db_password: SecretStr
    merchanthub_service_credential: SecretStr
    # Dedicated identity-signing key (base64-encoded PEM Ed25519 private key), separate from the service credential.
    merchanthub_identity_signing_key: SecretStr
    identity_issuer: str = Field(default="merchanthub-demo", pattern=r"^[a-z][a-z0-9-]{2,62}$")
    identity_audience: str = Field(default="warden", pattern=r"^[a-z][a-z0-9-]{2,62}$")
    # Demo customer passwords: read only by `seed`, which stores scrypt hashes. Never logged.
    merchanthub_demo_customer_001_password: SecretStr | None = None
    merchanthub_demo_customer_002_password: SecretStr | None = None

    @field_validator("merchanthub_identity_signing_key")
    @classmethod
    def _signing_key(cls, v: SecretStr) -> SecretStr:
        load_signing_key(v.get_secret_value())
        return v

    @field_validator("merchanthub_demo_customer_001_password", "merchanthub_demo_customer_002_password")
    @classmethod
    def _demo_password(cls, v: SecretStr | None) -> SecretStr | None:
        if v is None:
            return v
        raw = v.get_secret_value()
        if len(raw) < 12 or is_placeholder(raw):
            raise ValueError("must be at least 12 characters and not a placeholder value")
        return v

    @field_validator("merchanthub_db_password")
    @classmethod
    def _db_password(cls, v: SecretStr) -> SecretStr:
        if not v.get_secret_value().strip() or is_placeholder(v.get_secret_value()):
            raise ValueError("must be set and must not be a placeholder value")
        return v

    @field_validator("merchanthub_service_credential")
    @classmethod
    def _credential(cls, v: SecretStr) -> SecretStr:
        raw = v.get_secret_value()
        if is_placeholder(raw):
            raise ValueError("must not be a placeholder value")
        if len(raw) < MIN_CREDENTIAL_LENGTH:
            raise ValueError(f"must be at least {MIN_CREDENTIAL_LENGTH} characters")
        return v

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.merchanthub_db_user,
            password=self.merchanthub_db_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.merchanthub_db_name,
        )


def load_settings() -> Settings:
    try:
        return Settings()  # type: ignore[call-arg]
    except ValidationError as exc:
        problems = []
        for e in exc.errors(include_input=False, include_url=False, include_context=False):
            location = ".".join(str(p) for p in e["loc"]).upper() or "SETTINGS"
            problems.append(f"{location}: " + str(e["msg"]).removeprefix("Value error, "))
        raise ConfigurationError("Invalid configuration: " + "; ".join(problems)) from None
