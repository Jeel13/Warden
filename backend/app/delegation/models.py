"""Delegation, consent, task and budget persistence. Every relationship is organization-scoped."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String,
    UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

_ID = dict(default=uuid.uuid4, server_default=text("gen_random_uuid()"))
_NOW = dict(nullable=False, server_default=func.now())
U = UUID(as_uuid=True)


def _fk(cols, table, name):
    return ForeignKeyConstraint(["organization_id", cols], [f"{table}.organization_id", f"{table}.id"], name=name)


class ExternalUser(Base):
    """A trusted external identity reference (issuer and subject). No credentials or personal data."""

    __tablename__ = "external_users"
    __table_args__ = (
        UniqueConstraint("organization_id", "issuer", "subject", name="uq_external_users_identity"),
        UniqueConstraint("organization_id", "id", name="uq_external_users_org_id"),
        CheckConstraint("subject ~ '^[a-z0-9_]{1,64}$'", name="ck_external_users_subject"),
    )
    id: Mapped[uuid.UUID] = mapped_column(U, primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("organizations.id"), nullable=False)
    issuer: Mapped[str] = mapped_column(String, nullable=False)
    subject: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)


class UsedAssertion(Base):
    """Each identity assertion ID may be accepted once."""

    __tablename__ = "used_assertions"
    jti: Mapped[str] = mapped_column(String, primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ConsentSession(Base):
    __tablename__ = "consent_sessions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_consent_sessions_org_id"),
        _fk("agent_id", "agents", "fk_consent_sessions_agent_org"),
        _fk("service_id", "services", "fk_consent_sessions_service_org"),
        _fk("external_user_id", "external_users", "fk_consent_sessions_user_org"),
        CheckConstraint("status in ('pending','approved','rejected','exchanged')", name="ck_consent_sessions_status"),
        CheckConstraint("status in ('pending','rejected') or external_user_id is not null", name="ck_consent_sessions_user"),
        CheckConstraint("code_hash is null or length(code_hash) = 64", name="ck_consent_sessions_code_hash"),
        CheckConstraint("length(scope_hash) = 64", name="ck_consent_sessions_scope_hash"),
        CheckConstraint("expires_at > created_at", name="ck_consent_sessions_expiry"),
    )
    id: Mapped[uuid.UUID] = mapped_column(U, primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("organizations.id"), nullable=False)
    agent_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    credential_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("credentials.id"), nullable=False)
    service_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    scope: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    scope_hash: Mapped[str] = mapped_column(String, nullable=False)
    requested_ttl_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending", server_default=text("'pending'"))
    external_user_id: Mapped[uuid.UUID | None] = mapped_column(U)
    code_hash: Mapped[str | None] = mapped_column(String)
    code_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CustomerSession(Base):
    __tablename__ = "customer_sessions"
    __table_args__ = (
        _fk("external_user_id", "external_users", "fk_customer_sessions_user_org"),
        _fk("consent_session_id", "consent_sessions", "fk_customer_sessions_consent_org"),
        CheckConstraint("length(token_hash) = 64", name="ck_customer_sessions_hash"),
        CheckConstraint("expires_at > created_at", name="ck_customer_sessions_expiry"),
    )
    id: Mapped[uuid.UUID] = mapped_column(U, primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("organizations.id"), nullable=False)
    external_user_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    consent_session_id: Mapped[uuid.UUID | None] = mapped_column(U)  # null for a management session
    token_hash: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


_LIMIT_CHECKS = (
    "budget_used_cents >= 0 and (budget_cents is null or (budget_cents > 0 and budget_used_cents <= budget_cents))"
)


class Delegation(Base):
    """An upper authorization boundary consented to by a customer. It never grants access by itself."""

    __tablename__ = "delegations"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_delegations_org_id"),
        UniqueConstraint("consent_session_id", name="uq_delegations_consent"),
        _fk("agent_id", "agents", "fk_delegations_agent_org"),
        _fk("service_id", "services", "fk_delegations_service_org"),
        _fk("external_user_id", "external_users", "fk_delegations_user_org"),
        _fk("consent_session_id", "consent_sessions", "fk_delegations_consent_org"),
        CheckConstraint("status in ('active','revoked')", name="ck_delegations_status"),
        CheckConstraint("status = 'active' or revoked_at is not null", name="ck_delegations_revoked_at"),
        CheckConstraint(_LIMIT_CHECKS, name="ck_delegations_budget"),
        CheckConstraint("max_amount_cents is null or max_amount_cents > 0", name="ck_delegations_max_amount"),
        CheckConstraint("expires_at > created_at", name="ck_delegations_expiry"),
        Index("ix_delegations_org_created", "organization_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(U, primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("organizations.id"), nullable=False)
    agent_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    service_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    external_user_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    consent_session_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    operations: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    resource_constraints: Mapped[dict[str, list[str]]] = mapped_column(JSONB, nullable=False)
    budget_cents: Mapped[int | None] = mapped_column(Integer)
    budget_used_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    max_amount_cents: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String, nullable=False, default="active", server_default=text("'active'"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[str | None] = mapped_column(String)  # customer | admin


class TaskGrant(Base):
    """A short-lived narrowing of a delegation."""

    __tablename__ = "task_grants"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_task_grants_org_id"),
        _fk("agent_id", "agents", "fk_task_grants_agent_org"),
        _fk("delegation_id", "delegations", "fk_task_grants_delegation_org"),
        _fk("service_id", "services", "fk_task_grants_service_org"),
        CheckConstraint("status in ('active','completed','revoked')", name="ck_task_grants_status"),
        CheckConstraint(_LIMIT_CHECKS, name="ck_task_grants_budget"),
        CheckConstraint("max_amount_cents is null or max_amount_cents > 0", name="ck_task_grants_max_amount"),
        CheckConstraint("budget_operations_used >= 0 and budget_operations_used <= max_budget_operations",
                        name="ck_task_grants_operations"),
        CheckConstraint("expires_at > created_at", name="ck_task_grants_expiry"),
        Index("ix_task_grants_delegation", "delegation_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(U, primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("organizations.id"), nullable=False)
    agent_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    delegation_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    service_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    operations: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    resource_constraints: Mapped[dict[str, list[str]]] = mapped_column(JSONB, nullable=False)
    budget_cents: Mapped[int | None] = mapped_column(Integer)
    budget_used_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    max_amount_cents: Mapped[int | None] = mapped_column(Integer)
    max_budget_operations: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    budget_operations_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    status: Mapped[str] = mapped_column(String, nullable=False, default="active", server_default=text("'active'"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EndpointControl(Base):
    """Trusted per-operation execution controls (no API: created by the seed)."""

    __tablename__ = "endpoint_controls"
    __table_args__ = (
        UniqueConstraint("endpoint_id", name="uq_endpoint_controls_endpoint"),
        _fk("endpoint_id", "endpoints", "fk_endpoint_controls_endpoint_org"),
        CheckConstraint("budget_field is null or budget_field ~ '^[a-z][a-z0-9_]{0,31}$'", name="ck_endpoint_controls_field"),
    )
    id: Mapped[uuid.UUID] = mapped_column(U, primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("organizations.id"), nullable=False)
    endpoint_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    requires_task: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    budget_field: Mapped[str | None] = mapped_column(String)
    no_effect_statuses: Mapped[list[int]] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))


class BudgetReservation(Base):
    __tablename__ = "budget_reservations"
    __table_args__ = (
        UniqueConstraint("idempotency_scope", name="uq_budget_reservations_scope"),
        UniqueConstraint("api_request_id", name="uq_budget_reservations_request"),
        _fk("delegation_id", "delegations", "fk_budget_reservations_delegation_org"),
        _fk("task_grant_id", "task_grants", "fk_budget_reservations_task_org"),
        CheckConstraint("amount_cents > 0", name="ck_budget_reservations_amount"),
        CheckConstraint("status in ('reserved','consumed','released','unknown')", name="ck_budget_reservations_status"),
        CheckConstraint("length(idempotency_scope) = 64 and length(request_hash) = 64", name="ck_budget_reservations_hashes"),
    )
    id: Mapped[uuid.UUID] = mapped_column(U, primary_key=True, **_ID)
    organization_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("organizations.id"), nullable=False)
    api_request_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("api_requests.id"), nullable=False)
    delegation_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    task_grant_id: Mapped[uuid.UUID | None] = mapped_column(U)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_scope: Mapped[str] = mapped_column(String, nullable=False)
    request_hash: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="reserved", server_default=text("'reserved'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), **_NOW)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
