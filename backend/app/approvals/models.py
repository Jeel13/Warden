import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

U = UUID(as_uuid=True)
STATUSES = ("pending", "rejected", "expired", "invalidated", "executing", "executed", "failed", "unknown")
BLOCKING = ("pending", "executing", "executed", "unknown")  # one per idempotency scope


def _fk(col, table, name):
    return ForeignKeyConstraint(["organization_id", col], [f"{table}.organization_id", f"{table}.id"], name=name)


class Approval(Base):
    """An immutable request awaiting a human decision. Executed at most once through the approval workflow."""

    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("api_request_id", name="uq_approvals_request"),
        UniqueConstraint("execution_request_id", name="uq_approvals_execution_request"),
        UniqueConstraint("organization_id", "id", name="uq_approvals_org_id"),
        _fk("agent_id", "agents", "fk_approvals_agent_org"),
        _fk("service_id", "services", "fk_approvals_service_org"),
        _fk("endpoint_id", "endpoints", "fk_approvals_endpoint_org"),
        _fk("delegation_id", "delegations", "fk_approvals_delegation_org"),
        _fk("task_grant_id", "task_grants", "fk_approvals_task_org"),
        _fk("decided_by", "administrators", "fk_approvals_decider_org"),
        CheckConstraint("status in ('pending','rejected','expired','invalidated','executing','executed','failed','unknown')",
                        name="ck_approvals_status"),
        CheckConstraint("expires_at > created_at", name="ck_approvals_expiry"),
        CheckConstraint("length(request_hash) = 64", name="ck_approvals_hash"),
        CheckConstraint("idempotency_scope is null or length(idempotency_scope) = 64", name="ck_approvals_scope"),
        CheckConstraint("decision_note is null or length(decision_note) <= 500", name="ck_approvals_note"),
        CheckConstraint("(status in ('executing','executed','failed','unknown')) = (execution_request_id is not null)",
                        name="ck_approvals_execution"),
        CheckConstraint("status in ('pending','expired','invalidated') or decided_at is not null", name="ck_approvals_decided"),
        Index("ix_approvals_org_status", "organization_id", "status", "created_at"),
        Index("uq_approvals_blocking_scope", "idempotency_scope", unique=True,
              postgresql_where=text("idempotency_scope is not null and status in ('pending','executing','executed','unknown')")),
    )
    id: Mapped[uuid.UUID] = mapped_column(U, primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()"))
    organization_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("organizations.id"), nullable=False)
    api_request_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("api_requests.id"), nullable=False)
    agent_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    credential_id: Mapped[uuid.UUID] = mapped_column(U, ForeignKey("credentials.id"), nullable=False)
    service_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    endpoint_id: Mapped[uuid.UUID] = mapped_column(U, nullable=False)
    delegation_id: Mapped[uuid.UUID | None] = mapped_column(U)
    task_grant_id: Mapped[uuid.UUID | None] = mapped_column(U)
    operation_id: Mapped[str] = mapped_column(String, nullable=False)
    http_method: Mapped[str] = mapped_column(String, nullable=False)
    request: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # validated fields only
    request_hash: Mapped[str] = mapped_column(String, nullable=False)
    policy_snapshot: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    review_requirements: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    idempotency_scope: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending", server_default=text("'pending'"))
    status_reason: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(U)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String)
    execution_request_id: Mapped[uuid.UUID | None] = mapped_column(U, ForeignKey("api_requests.id"))
    upstream_status: Mapped[int | None] = mapped_column(Integer)
