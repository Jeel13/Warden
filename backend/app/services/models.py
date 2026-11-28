import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String,
    UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

_UUID_DEFAULT = dict(default=uuid.uuid4, server_default=text("gen_random_uuid()"))


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("organization_id", "slug", name="uq_services_org_slug"),
        UniqueConstraint("organization_id", "id", name="uq_services_org_id"),
        CheckConstraint("slug ~ '^[a-z][a-z0-9-]{1,62}$'", name="ck_services_slug"),
        CheckConstraint("length(name) between 1 and 100", name="ck_services_name"),
        CheckConstraint("timeout_ms between 100 and 10000", name="ck_services_timeout"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, **_UUID_DEFAULT)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    slug: Mapped[str] = mapped_column(String, nullable=False)
    upstream_base_url: Mapped[str] = mapped_column(String, nullable=False)
    auth_config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"), default=True)
    timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("5000"), default=5000)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Endpoint(Base):
    __tablename__ = "endpoints"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "service_id"], ["services.organization_id", "services.id"],
            name="fk_endpoints_service_org",
        ),
        UniqueConstraint("service_id", "operation_id", name="uq_endpoints_service_operation"),
        UniqueConstraint("service_id", "route_signature", name="uq_endpoints_service_route"),
        CheckConstraint(
            r"operation_id ~ '^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$'", name="ck_endpoints_operation_id"
        ),
        CheckConstraint("method in ('GET','POST','PUT','PATCH','DELETE')", name="ck_endpoints_method"),
        CheckConstraint("risk_level in ('low','medium','high')", name="ck_endpoints_risk_level"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, **_UUID_DEFAULT)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    service_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    operation_id: Mapped[str] = mapped_column(String, nullable=False)
    method: Mapped[str] = mapped_column(String, nullable=False)
    path_template: Mapped[str] = mapped_column(String, nullable=False)
    route_signature: Mapped[str] = mapped_column(String, nullable=False)
    resource_context: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    request_schema: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    risk_level: Mapped[str] = mapped_column(String, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"), default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
