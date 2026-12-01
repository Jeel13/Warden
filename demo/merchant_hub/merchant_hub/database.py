"""Models and engine. The schema is created by the explicit `init-schema` command (approved exception to
Alembic: MerchantHub is a demonstration service). `init_schema` only creates missing tables."""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from merchant_hub.config import Settings


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("id ~ '^[a-z0-9_]{1,64}$'", name="ck_customers_id"),
        CheckConstraint("status in ('active','suspended')", name="ck_customers_status"),
    )
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String, nullable=True)  # scrypt; null until seeded
    status: Mapped[str] = mapped_column(String, nullable=False, default="active", server_default=text("'active'"))
    refunds_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("id > 0", name="ck_orders_id"),
        CheckConstraint("status in ('processing','shipped','delivered','cancelled','deleted')", name="ck_orders_status"),
        CheckConstraint("total_cents > 0", name="ck_orders_total"),
        CheckConstraint("refunded_cents >= 0 and refunded_cents <= total_cents", name="ck_orders_refunded"),
        CheckConstraint("currency = 'USD'", name="ck_orders_currency"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    total_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    refunded_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    currency: Mapped[str] = mapped_column(String, nullable=False, default="USD", server_default=text("'USD'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Refund(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint("amount_cents > 0", name="ck_refunds_amount"),
        CheckConstraint("currency = 'USD'", name="ck_refunds_currency"),
    )
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), nullable=False, index=True)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[str | None] = mapped_column(String, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    request_hash: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(settings.database_url, pool_pre_ping=True, connect_args={"connect_timeout": 5})


def session_factory(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


# Columns added after the first schema version. `init-schema` adds them to existing tables if missing.
_ADDED_COLUMNS = [
    # Specification 10: order IDs for per-session demonstration fixtures, far above the seeded orders.
    "CREATE SEQUENCE IF NOT EXISTS demo_order_seq START WITH 500000 MAXVALUE 999999999",
    "ALTER TABLE customers ADD COLUMN IF NOT EXISTS password_hash text",
    "ALTER TABLE customers ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'active' "
    "CONSTRAINT ck_customers_status CHECK (status in ('active','suspended'))",
    "ALTER TABLE customers ADD COLUMN IF NOT EXISTS refunds_enabled boolean NOT NULL DEFAULT true",
]


async def init_schema(engine: AsyncEngine) -> None:
    """Create missing tables and add missing columns. Idempotent. Never drops or rewrites data."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, checkfirst=True)
        for statement in _ADDED_COLUMNS:
            await conn.execute(text(statement))
