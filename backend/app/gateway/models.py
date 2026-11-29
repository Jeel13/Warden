import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

EXECUTION_STATUSES = ("not_dispatched", "dispatching", "confirmed_response", "failed_pre_dispatch", "unknown")


class ApiRequest(Base):
    """One authenticated gateway request. Early failures leave the later columns null."""

    __tablename__ = "api_requests"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "agent_id"], ["agents.organization_id", "agents.id"], name="fk_api_requests_agent_org"),
        ForeignKeyConstraint(["organization_id", "service_id"], ["services.organization_id", "services.id"], name="fk_api_requests_service_org"),
        CheckConstraint("decision is null or decision in ('ALLOW','DENY','REVIEW')", name="ck_api_requests_decision"),
        CheckConstraint(
            "execution_status in ('not_dispatched','dispatching','confirmed_response','failed_pre_dispatch','unknown')",
            name="ck_api_requests_execution_status",
        ),
        CheckConstraint("upstream_status is null or upstream_status between 100 and 599", name="ck_api_requests_upstream_status"),
        CheckConstraint("upstream_status is null or execution_status = 'confirmed_response'", name="ck_api_requests_upstream_confirmed"),
        CheckConstraint("latency_ms is null or latency_ms >= 0", name="ck_api_requests_latency"),
        CheckConstraint("trace is null or jsonb_typeof(trace) = 'object'", name="ck_api_requests_trace"),
        CheckConstraint("origin in ('agent','approval_execution')", name="ck_api_requests_origin"),
        Index("ix_api_requests_org_created", "organization_id", "created_at"),
        Index("ix_api_requests_agent_created", "agent_id", "created_at"),
        ForeignKeyConstraint(["organization_id", "delegation_id"], ["delegations.organization_id", "delegations.id"],
                             name="fk_api_requests_delegation_org"),
        ForeignKeyConstraint(["organization_id", "task_grant_id"], ["task_grants.organization_id", "task_grants.id"],
                             name="fk_api_requests_task_org"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)  # the server-generated request ID
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    credential_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("credentials.id"), nullable=False)
    service_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    endpoint_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("endpoints.id"))
    operation_id: Mapped[str | None] = mapped_column(String)
    http_method: Mapped[str] = mapped_column(String, nullable=False)
    decision: Mapped[str | None] = mapped_column(String)
    reason_code: Mapped[str | None] = mapped_column(String)  # precise internal reason
    error_code: Mapped[str | None] = mapped_column(String)  # stable external error code returned, if any
    evidence: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))
    execution_status: Mapped[str] = mapped_column(String, nullable=False, default="not_dispatched", server_default=text("'not_dispatched'"))
    upstream_status: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delegation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    task_grant_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Specification 08: the bounded authorization trace (null for requests recorded before it existed) and
    # whether the row is an agent submission or the execution of an approved request.
    trace: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    origin: Mapped[str] = mapped_column(String, nullable=False, default="agent", server_default=text("'agent'"))
