"""Idempotent PostgreSQL role and database provisioning.

Runs only in the on-demand `backend-tools` service, which is the one place that holds the
administrator credentials. Never imported by the application.
"""

import re
from collections.abc import Callable

import psycopg
from psycopg import sql
from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import ConfigurationError, is_placeholder

IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{2,31}")
ROLE_ATTRIBUTES = sql.SQL("LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")


class AdminSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    postgres_admin_user: str
    postgres_admin_password: SecretStr
    postgres_host: str = Field(min_length=1)
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str  # Warden database
    postgres_user: str  # Warden runtime role
    postgres_password: SecretStr
    merchanthub_db_name: str
    merchanthub_db_user: str  # MerchantHub runtime role
    merchanthub_db_password: SecretStr

    @field_validator(
        "postgres_admin_user", "postgres_db", "postgres_user", "merchanthub_db_name", "merchanthub_db_user"
    )
    @classmethod
    def _identifier(cls, value: str) -> str:
        if not IDENTIFIER.fullmatch(value):
            raise ValueError("must match [a-z_][a-z0-9_]{2,31}")
        return value

    @field_validator("postgres_admin_password", "postgres_password", "merchanthub_db_password")
    @classmethod
    def _password(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not raw.strip() or is_placeholder(raw):
            raise ValueError("must be set and must not be a placeholder value")
        return value

    @model_validator(mode="after")
    def _distinct(self) -> "AdminSettings":
        roles = {self.postgres_admin_user, self.postgres_user, self.merchanthub_db_user}
        if len(roles) != 3:
            raise ValueError("admin, Warden and MerchantHub role names must all differ")
        if len({self.postgres_db, self.merchanthub_db_name}) != 2:
            raise ValueError("Warden and MerchantHub database names must differ")
        passwords = {
            self.postgres_admin_password.get_secret_value(),
            self.postgres_password.get_secret_value(),
            self.merchanthub_db_password.get_secret_value(),
        }
        if len(passwords) != 3:
            raise ValueError("admin, Warden and MerchantHub passwords must all differ")
        return self


def load_admin_settings() -> AdminSettings:
    try:
        return AdminSettings()  # type: ignore[call-arg]
    except ValidationError as exc:
        problems = []
        for e in exc.errors(include_input=False, include_url=False, include_context=False):
            location = ".".join(str(part) for part in e["loc"]).upper() or "SETTINGS"
            problems.append(f"{location}: " + str(e["msg"]).removeprefix("Value error, "))
        raise ConfigurationError("Invalid configuration: " + "; ".join(problems)) from None


def connect(cfg: AdminSettings, dbname: str, user: str | None = None, password: str | None = None):
    return psycopg.connect(
        dbname=dbname,
        user=user or cfg.postgres_admin_user,
        password=password or cfg.postgres_admin_password.get_secret_value(),
        host=cfg.postgres_host,
        port=cfg.postgres_port,
        autocommit=True,
        connect_timeout=5,
    )


def _ensure_role(conn, name: str, password: SecretStr, log: Callable[[str], None]) -> None:
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone()
    ident = sql.Identifier(name)
    if not exists:
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(ident))
    # Re-applied on every run so rotated passwords take effect.
    conn.execute(
        sql.SQL("ALTER ROLE {} {} PASSWORD {}").format(
            ident, ROLE_ATTRIBUTES, sql.Literal(password.get_secret_value())
        )
    )
    log(f"role {name}: {'ensured' if exists else 'created'}")


def _ensure_database(conn, name: str, owner: str, log: Callable[[str], None]) -> None:
    exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
    if not exists:
        conn.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), sql.Identifier(owner)))
    else:
        conn.execute(sql.SQL("ALTER DATABASE {} OWNER TO {}").format(sql.Identifier(name), sql.Identifier(owner)))
    conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name), sql.Identifier(owner)))
    log(f"database {name}: {'created' if not exists else 'ensured'} (owner {owner})")


def _fix_ownership(cfg: AdminSettings, dbname: str, owner: str, log: Callable[[str], None]) -> None:
    """Make the role own the public schema and its tables. Never drops or rewrites data."""
    with connect(cfg, dbname) as conn:
        conn.execute(sql.SQL("ALTER SCHEMA public OWNER TO {}").format(sql.Identifier(owner)))
        conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        tables = [r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
        for table in tables:
            conn.execute(
                sql.SQL("ALTER TABLE public.{} OWNER TO {}").format(sql.Identifier(table), sql.Identifier(owner))
            )
    log(f"database {dbname}: schema and {len(tables)} table(s) owned by {owner}")


def provision(cfg: AdminSettings, include_test_databases: bool, log: Callable[[str], None] = print) -> None:
    targets = [(cfg.postgres_db, cfg.postgres_user), (cfg.merchanthub_db_name, cfg.merchanthub_db_user)]
    if include_test_databases:
        targets += [("warden_test", cfg.postgres_user), ("merchanthub_test", cfg.merchanthub_db_user),
                    ("merchanthub_e2e", cfg.merchanthub_db_user)]
    with connect(cfg, "postgres") as conn:
        _ensure_role(conn, cfg.postgres_user, cfg.postgres_password, log)
        _ensure_role(conn, cfg.merchanthub_db_user, cfg.merchanthub_db_password, log)
        for name, owner in targets:
            _ensure_database(conn, name, owner, log)
        conn.execute("REVOKE CONNECT ON DATABASE postgres FROM PUBLIC")
        log("database postgres: PUBLIC connect revoked")
    for name, owner in targets:
        _fix_ownership(cfg, name, owner, log)
