import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, String, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

_ID = dict(default=uuid.uuid4, server_default=text("gen_random_uuid()"))
_NOW = dict(nullable=False, server_default=func.now())


class Administrator(Base):
    __tablename__ = "administrators"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_administrators_org_id"),
        CheckConstraint("username ~ '^[a-z][a-z0-9_.-]{2,31}$'", name="ck_administrators_username"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    username: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"), default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)


class AdminSession(Base):
    __tablename__ = "admin_sessions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "administrator_id"], ["administrators.organization_id", "administrators.id"],
            name="fk_admin_sessions_admin_org",
        ),
        CheckConstraint("length(token_hash) = 64", name="ck_admin_sessions_hash"),
        CheckConstraint("expires_at > created_at", name="ck_admin_sessions_expiry"),
        Index("ix_admin_sessions_administrator", "administrator_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    administrator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    token_hash: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Agent(Base):
    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_agents_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_agents_org_name"),
        CheckConstraint("length(name) between 1 and 100", name="ck_agents_name"),
        CheckConstraint("description is null or length(description) <= 500", name="ck_agents_description"),
        CheckConstraint("agent_type in ('independent','delegated')", name="ck_agents_type"),
        CheckConstraint("status in ('active','suspended','revoked')", name="ck_agents_status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(String)
    agent_type: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, server_default=text("'active'"), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)


class Credential(Base):
    __tablename__ = "credentials"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "agent_id"], ["agents.organization_id", "agents.id"], name="fk_credentials_agent_org"
        ),
        CheckConstraint("length(token_hash) = 64", name="ck_credentials_hash"),
        CheckConstraint("label is null or length(label) <= 64", name="ck_credentials_label"),
        CheckConstraint("expires_at > created_at", name="ck_credentials_expiry"),
        CheckConstraint("purpose in ('independent','bootstrap','delegated','task')", name="ck_credentials_purpose"),
        CheckConstraint(
            "(purpose in ('independent','bootstrap') and delegation_id is null and task_grant_id is null)"
            " or (purpose = 'delegated' and delegation_id is not null and task_grant_id is null)"
            " or (purpose = 'task' and delegation_id is not null and task_grant_id is not null)",
            name="ck_credentials_binding"),
        ForeignKeyConstraint(["organization_id", "delegation_id"], ["delegations.organization_id", "delegations.id"],
                             name="fk_credentials_delegation_org"),
        ForeignKeyConstraint(["organization_id", "task_grant_id"], ["task_grants.organization_id", "task_grants.id"],
                             name="fk_credentials_task_org"),
        Index("ix_credentials_agent", "agent_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    token_hash: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    label: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    purpose: Mapped[str] = mapped_column(String, nullable=False)
    delegation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    task_grant_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
