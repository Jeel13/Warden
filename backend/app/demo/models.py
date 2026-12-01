import uuid
from datetime import datetime
from typing import Any
from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base

LIVE = ("provisioning", "active")


class DemoSession(Base):
    __tablename__ = "demo_sessions"
    __table_args__ = (
        CheckConstraint("status in ('provisioning','active','ending','ended','failed')", name="ck_demo_sessions_status"),
        CheckConstraint("fixture_prefix ~ '^d[0-9a-f]{8}$'", name="ck_demo_sessions_prefix"),
        CheckConstraint("status <> 'active' or (token_hash is not null and process_epoch is not null)", name="ck_demo_sessions_active"),
        Index("uq_demo_sessions_live", text("(true)"), unique=True, postgresql_where=text("status in ('provisioning','active')")),
        Index("ix_demo_sessions_cleanup", "status", postgresql_where=text("not (warden_cleanup_done and hub_cleanup_done)")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()"))
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False)
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    process_epoch: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    fixture_prefix: Mapped[str] = mapped_column(String(9), nullable=False, unique=True)
    fixtures: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    credential_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    delegation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    approval_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    request_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    steps: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    warden_cleanup_done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    hub_cleanup_done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[str | None] = mapped_column(String(32))


class DemoControl(Base):
    __tablename__ = "demo_control"
    __table_args__ = (CheckConstraint("id = 1", name="ck_demo_control_single_row"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    access_code_hash: Mapped[str | None] = mapped_column(String)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
