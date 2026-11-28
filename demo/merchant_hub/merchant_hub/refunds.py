"""Simulated refund transaction. No real payment system is involved."""

import hashlib
import re

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from merchant_hub.database import Order, Refund
from merchant_hub.errors import HubError

IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_-]{16,64}")
MAX_REFUND_CENTS = 100_000_000


class RefundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    amount_cents: StrictInt = Field(ge=1, le=MAX_REFUND_CENTS)
    currency: str = Field(pattern=r"^USD$")
    reason: str | None = Field(default=None, max_length=200)


def refundable(order: Order) -> int:
    return 0 if order.status in ("cancelled", "deleted") else order.total_cents - order.refunded_cents


def request_hash(order_id: int, amount_cents: int, currency: str) -> str:
    return hashlib.sha256(f"{order_id}|{amount_cents}|{currency}".encode()).hexdigest()


def refund_body(refund: Refund, order: Order) -> dict:
    return {
        "refund_id": str(refund.id),
        "order_id": refund.order_id,
        "amount_cents": refund.amount_cents,
        "currency": refund.currency,
        "status": "simulated",
        "simulated": True,
        "refundable_amount_cents": refundable(order),
    }


async def execute_refund(
    factory: async_sessionmaker, order_id: int, customer_id: str | None, key: str, req: RefundRequest
) -> tuple[dict, bool]:
    """Returns (response body, created). Raises HubError for business failures."""
    digest = request_hash(order_id, req.amount_cents, req.currency)
    for attempt in (1, 2):
        try:
            async with factory() as session, session.begin():
                # The row lock serializes every refund for this order.
                order = await session.scalar(
                    select(Order).where(Order.id == order_id, Order.status != "deleted").with_for_update()
                )
                if order is None or (customer_id is not None and order.customer_id != customer_id):
                    raise HubError(404, "not_found")
                existing = await session.scalar(select(Refund).where(Refund.idempotency_key == key))
                if existing is not None:
                    if existing.request_hash != digest:
                        raise HubError(409, "idempotency_key_conflict")
                    return refund_body(existing, order), False
                if order.status == "cancelled":
                    raise HubError(409, "order_not_refundable")
                if req.amount_cents > refundable(order):
                    raise HubError(409, "refund_exceeds_balance")
                refund = Refund(
                    order_id=order.id, amount_cents=req.amount_cents, currency=req.currency,
                    reason=req.reason, idempotency_key=key, request_hash=digest,
                )
                session.add(refund)
                order.refunded_cents += req.amount_cents
                await session.flush()
                return refund_body(refund, order), True
        except IntegrityError:
            # Same key raced in through a different order. Retry once so the key is now visible.
            if attempt == 2:
                raise HubError(409, "idempotency_key_conflict") from None
    raise HubError(500, "internal_error")  # pragma: no cover
