"""Environment-based settings with fail-fast validation.

Error messages name the offending variable but never print its value.
"""

from enum import StrEnum
from functools import lru_cache

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

from app.core.urls import InvalidOrigin, normalize_origin

PLACEHOLDER_VALUES = frozenset(
    {"password", "changeme", "secret", "postgres", "admin", "warden", "test", "example"}
)
PRODUCTION_MIN_PASSWORD_LENGTH = 32
MIN_SERVICE_CREDENTIAL_LENGTH = 32


class AppEnv(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class ConfigurationError(RuntimeError):
    """Invalid configuration. The message never contains configuration values."""


def is_placeholder(value: str) -> bool:
    normalized = value.strip().lower()
    compact = normalized.replace("_", "").replace("-", "")
    return normalized in PLACEHOLDER_VALUES or "changeme" in compact


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    app_env: AppEnv
    log_level: str = "INFO"
    docs_enabled: bool = False

    postgres_user: str = Field(min_length=1)
    postgres_password: SecretStr
    postgres_db: str = Field(min_length=1)
    postgres_host: str = Field(min_length=1)
    postgres_port: int = Field(default=5432, ge=1, le=65535)

    merchanthub_base_url: str = Field(min_length=1)
    # Privileged service credential Warden presents to MerchantHub. Never logged, audited or returned.
    merchanthub_service_credential: SecretStr

    admin_allowed_origins: str = "http://127.0.0.1:5173,http://localhost:5173"
    agent_credential_default_ttl_seconds: int = Field(default=86400, ge=60)
    agent_credential_max_ttl_seconds: int = Field(default=604800, ge=60, le=2_592_000)

    @field_validator("postgres_user", "postgres_db", "postgres_host")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("merchanthub_base_url")
    @classmethod
    def _origin_valid(cls, value: str) -> str:
        try:
            return normalize_origin(value)
        except InvalidOrigin:
            raise ValueError("must be an http(s) origin without path, query or credentials") from None

    @field_validator("admin_allowed_origins")
    @classmethod
    def _origins_valid(cls, value: str) -> str:
        items = [item.strip() for item in value.split(",") if item.strip()]
        if not items:
            raise ValueError("must list at least one origin")
        try:
            return ",".join(normalize_origin(item) for item in items)
        except InvalidOrigin:
            raise ValueError("must be a comma-separated list of http(s) origins without wildcards") from None

    @field_validator("merchanthub_service_credential")
    @classmethod
    def _service_credential_valid(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if is_placeholder(raw):
            raise ValueError("must not be a placeholder value")
        if len(raw) < MIN_SERVICE_CREDENTIAL_LENGTH:
            raise ValueError(f"must be at least {MIN_SERVICE_CREDENTIAL_LENGTH} characters")
        return value

    @field_validator("postgres_password")
    @classmethod
    def _password_valid(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not raw.strip():
            raise ValueError("must not be blank")
        if is_placeholder(raw):
            raise ValueError("must not be a placeholder value")
        return value

    @field_validator("log_level")
    @classmethod
    def _log_level_valid(cls, value: str) -> str:
        level = value.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("must be a standard logging level")
        return level

    @model_validator(mode="after")
    def _credential_ttl(self) -> "Settings":
        if self.agent_credential_default_ttl_seconds > self.agent_credential_max_ttl_seconds:
            raise ValueError("AGENT_CREDENTIAL_DEFAULT_TTL_SECONDS must not exceed the maximum")
        return self

    @model_validator(mode="after")
    def _production_rules(self) -> "Settings":
        if self.app_env is AppEnv.PRODUCTION:
            if len(self.postgres_password.get_secret_value()) < PRODUCTION_MIN_PASSWORD_LENGTH:
                raise ValueError(
                    f"POSTGRES_PASSWORD must be at least {PRODUCTION_MIN_PASSWORD_LENGTH} "
                    "characters in production"
                )
            if self.docs_enabled:
                raise ValueError("DOCS_ENABLED must be false in production")
            if any(not origin.startswith("https://") for origin in self.allowed_origins):
                raise ValueError("ADMIN_ALLOWED_ORIGINS must use https in production")
        return self

    @property
    def allowed_origins(self) -> tuple[str, ...]:
        return tuple(self.admin_allowed_origins.split(","))

    @property
    def is_production(self) -> bool:
        return self.app_env is AppEnv.PRODUCTION

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


def load_settings() -> Settings:
    """Load settings from the environment, raising ConfigurationError without leaking values."""
    try:
        return Settings()  # type: ignore[call-arg]
    except ValidationError as exc:
        problems = []
        for err in exc.errors(include_input=False, include_url=False, include_context=False):
            location = ".".join(str(part) for part in err["loc"]).upper() or "SETTINGS"
            message = str(err["msg"]).removeprefix("Value error, ")
            problems.append(f"{location}: {message}")
        raise ConfigurationError("Invalid configuration: " + "; ".join(problems)) from None


@lru_cache
def get_settings() -> Settings:
    return load_settings()
