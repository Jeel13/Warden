"""Idempotent administrator provisioning. Used only by the `provision-admin` CLI command."""

import re
from dataclasses import dataclass

from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditContext, audit
from app.core.config import ConfigurationError, is_placeholder
from app.identity.admin_auth import revoke_all_sessions
from app.identity.models import Administrator
from app.identity.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, hash_password, verify_password
from app.organizations.models import Organization
from app.organizations.seed import DEMO_ORG_SLUG

_USERNAME = re.compile(r"[a-z][a-z0-9_.-]{2,31}")


class AdminProvisionSettings(BaseSettings):
    """Read only by the provisioning command, which runs in the on-demand `admin-provision` service."""

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)
    admin_username: str
    admin_password: SecretStr

    @field_validator("admin_username")
    @classmethod
    def _username(cls, value: str) -> str:
        if not _USERNAME.fullmatch(value):
            raise ValueError("must match [a-z][a-z0-9_.-]{2,31}")
        return value

    @field_validator("admin_password")
    @classmethod
    def _password(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not MIN_PASSWORD_LENGTH <= len(raw) <= MAX_PASSWORD_LENGTH:
            raise ValueError(f"must be {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters")
        if is_placeholder(raw):
            raise ValueError("must not be a placeholder value")
        return value


def load_provision_settings() -> AdminProvisionSettings:
    try:
        return AdminProvisionSettings()  # type: ignore[call-arg]
    except ValidationError as exc:
        problems = [
            ".".join(str(p) for p in e["loc"]).upper() + ": " + str(e["msg"]).removeprefix("Value error, ")
            for e in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        raise ConfigurationError("Invalid configuration: " + "; ".join(problems)) from None


@dataclass(frozen=True)
class ProvisionResult:
    outcome: str  # created | unchanged | password_mismatch | password_updated | organization_missing

    @property
    def exit_code(self) -> int:
        return {"created": 0, "unchanged": 0, "password_updated": 0, "password_mismatch": 3, "organization_missing": 1}[self.outcome]


async def provision_admin(
    session: AsyncSession, username: str, password: str, *, update_password: bool = False
) -> ProvisionResult:
    """Create the administrator for the demo organization, or verify it. Caller commits."""
    organization_id = await session.scalar(select(Organization.id).where(Organization.slug == DEMO_ORG_SLUG))
    if organization_id is None:
        return ProvisionResult("organization_missing")
    admin = await session.scalar(select(Administrator).where(Administrator.username == username))
    ctx = AuditContext("system")
    if admin is None:
        admin = Administrator(organization_id=organization_id, username=username, password_hash=hash_password(password))
        session.add(admin)
        await session.flush()
        await audit.record(session, ctx, organization_id=organization_id, event_type="admin.provisioned",
                           target_type="administrator", target_id=admin.id)
        return ProvisionResult("created")
    if admin.organization_id != organization_id:
        return ProvisionResult("password_mismatch")
    if verify_password(admin.password_hash, password):
        return ProvisionResult("unchanged")
    if not update_password:
        return ProvisionResult("password_mismatch")
    admin.password_hash = hash_password(password)
    revoked = await revoke_all_sessions(session, admin.id)
    await audit.record(session, ctx, organization_id=organization_id, event_type="admin.password_updated",
                       target_type="administrator", target_id=admin.id, metadata={"sessions_revoked": revoked})
    return ProvisionResult("password_updated")

