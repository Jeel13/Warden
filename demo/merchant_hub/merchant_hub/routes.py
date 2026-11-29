import re
from typing import Literal
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from merchant_hub.database import Customer, Order
from merchant_hub.errors import HubError
from merchant_hub.jsonbody import BodyError, read_json_object
from merchant_hub.refunds import IDEMPOTENCY_KEY, RefundRequest, execute_refund, refundable
from merchant_hub.identity import entitled_operations
from merchant_hub.passwords import verify_password
from merchant_hub.seed import INVENTORY, PRODUCTS

router = APIRouter()
ORDER_ID = Path(pattern=r"^[1-9][0-9]{0,8}$")
CUSTOMER_ID = Path(pattern=r"^[a-z0-9_]{1,64}$")
CUSTOMER_PATTERN = re.compile(r"[a-z0-9_]{1,64}")


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


def delegated_customer(request: Request) -> str | None:
    return request.state.customer_id


async def require_entitled(session: AsyncSession, request: Request, operation: str) -> None:
    """Delegated callers must be currently entitled, checked here at execution time, not only by Warden."""
    caller = delegated_customer(request)
    if caller is None:
        return
    customer = await session.get(Customer, caller)
    if customer is None or operation not in entitled_operations(customer.status, customer.refunds_enabled):
        raise HubError(403, "not_entitled", "The customer is not entitled to this operation.")


def forbid_delegated(request: Request) -> None:
    if delegated_customer(request) is not None:
        raise HubError(403, "forbidden_for_delegated", "Not available to delegated callers.")


async def load_order(session: AsyncSession, order_id: str, customer_id: str | None) -> Order:
    """Deleted and non-owned orders are indistinguishable from missing ones."""
    order = await session.scalar(select(Order).where(Order.id == int(order_id), Order.status != "deleted"))
    if order is None or (customer_id is not None and order.customer_id != customer_id):
        raise HubError(404, "not_found")
    return order


def order_body(order: Order) -> dict:
    return {
        "order_id": order.id, "customer_id": order.customer_id, "status": order.status,
        "total_cents": order.total_cents, "refunded_cents": order.refunded_cents,
        "refundable_amount_cents": refundable(order), "currency": order.currency,
    }


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/products")
async def products() -> list[dict]:
    return PRODUCTS


@router.get("/inventory")
async def inventory(request: Request) -> list[dict]:
    forbid_delegated(request)
    return INVENTORY


@router.get("/orders/{order_id}")
async def get_order(request: Request, order_id: str = ORDER_ID, session: AsyncSession = Depends(get_session)) -> dict:
    await require_entitled(session, request, "orders.read")
    return order_body(await load_order(session, order_id, delegated_customer(request)))


@router.get("/orders/{order_id}/tracking")
async def tracking(request: Request, order_id: str = ORDER_ID, session: AsyncSession = Depends(get_session)) -> dict:
    await require_entitled(session, request, "orders.tracking")
    order = await load_order(session, order_id, delegated_customer(request))
    number = None if order.status in ("processing", "cancelled") else f"TRK-{order.id}"
    status = {"processing": "label_pending", "shipped": "in_transit", "delivered": "delivered", "cancelled": "cancelled"}[order.status]
    return {"order_id": order.id, "tracking_number": number, "status": status}


@router.post("/orders/{order_id}/refund")
async def refund(request: Request, order_id: str = ORDER_ID) -> JSONResponse:
    key = request.headers.getlist("idempotency-key")
    if len(key) != 1 or not IDEMPOTENCY_KEY.fullmatch(key[0]):
        raise HubError(422, "invalid_idempotency_key", "Idempotency-Key header is required and must be 16-64 URL-safe characters.")
    try:
        data = await read_json_object(request)
    except BodyError as exc:
        raise HubError(exc.status, exc.code) from None
    try:
        parsed = RefundRequest.model_validate(data)
    except ValidationError:
        raise HubError(422, "validation_error", "Request validation failed.") from None
    async with request.app.state.session_factory() as session:
        await require_entitled(session, request, "orders.refund")
    body, created = await execute_refund(
        request.app.state.session_factory, int(order_id), delegated_customer(request), key[0], parsed
    )
    return JSONResponse(body, status_code=201 if created else 200)


@router.delete("/orders/{order_id}")
async def delete_order(request: Request, order_id: str = ORDER_ID, session: AsyncSession = Depends(get_session)) -> dict:
    async with session.begin():
        order = await session.scalar(
            select(Order).where(Order.id == int(order_id), Order.status != "deleted").with_for_update()
        )
        if order is None or (delegated_customer(request) is not None and order.customer_id != delegated_customer(request)):
            raise HubError(404, "not_found")
        order.status = "deleted"
    return {"order_id": int(order_id), "status": "deleted"}


@router.get("/customers/{customer_id}")
async def get_customer(request: Request, customer_id: str = CUSTOMER_ID, session: AsyncSession = Depends(get_session)) -> dict:
    caller = delegated_customer(request)
    await require_entitled(session, request, "customers.read")
    customer = await session.get(Customer, customer_id)
    if customer is None or (caller is not None and caller != customer.id):
        raise HubError(404, "not_found")
    return {"customer_id": customer.id, "name": customer.name}


@router.get("/reports/revenue")
async def revenue(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    forbid_delegated(request)
    gross, refunded = (await session.execute(
        select(func.coalesce(func.sum(Order.total_cents), 0), func.coalesce(func.sum(Order.refunded_cents), 0))
        .where(Order.status != "deleted")
    )).one()
    return {"currency": "USD", "gross_cents": int(gross), "refunded_cents": int(refunded), "net_cents": int(gross - refunded)}


# ---- trusted authorization context (called by Warden only; no delegated-customer filter) ----
@router.get("/internal/context/orders/{order_id}")
async def order_context(order_id: str = ORDER_ID, session: AsyncSession = Depends(get_session)) -> dict:
    order = await load_order(session, order_id, None)
    return {
        "resource_type": "order", "resource_id": str(order.id), "owner_id": order.customer_id,
        "status": order.status, "refundable_amount_cents": refundable(order),
    }


@router.get("/internal/context/customers/{customer_id}")
async def customer_context(customer_id: str = CUSTOMER_ID, session: AsyncSession = Depends(get_session)) -> dict:
    customer = await session.get(Customer, customer_id)
    if customer is None:
        raise HubError(404, "not_found")
    return {
        "resource_type": "customer", "resource_id": customer.id, "owner_id": customer.id,
        "status": "active", "refundable_amount_cents": None,
    }


@router.get("/internal/context/customers/{customer_id}/entitlements")
async def customer_entitlements(customer_id: str = CUSTOMER_ID, session: AsyncSession = Depends(get_session)) -> dict:
    """Current, authoritative entitlements. Warden re-reads these on every delegated request."""
    customer = await session.get(Customer, customer_id)
    if customer is None:
        raise HubError(404, "not_found")
    return {"subject": customer.id, "status": customer.status,
            "operations": entitled_operations(customer.status, customer.refunds_enabled)}


class AssertionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    purpose: Literal["consent", "manage"]
    consent_session_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


@router.post("/internal/identity/assertions")
async def identity_assertion(request: Request) -> dict:
    """Verify a customer's password and return a short-lived signed identity assertion for Warden."""
    try:
        data = await read_json_object(request)
        body = AssertionRequest.model_validate(data)
    except (BodyError, ValidationError):
        raise HubError(422, "validation_error", "Request validation failed.") from None
    if (body.purpose == "consent") != (body.consent_session_id is not None):
        raise HubError(422, "validation_error", "Request validation failed.")
    async with request.app.state.session_factory() as session:
        customer = await session.get(Customer, body.username) if CUSTOMER_PATTERN.fullmatch(body.username) else None
    ok = verify_password(customer.password_hash if customer else None, body.password)
    if not ok or customer is None or customer.status != "active":
        raise HubError(401, "invalid_credentials", "Invalid credentials.")
    return {"assertion": request.app.state.signer.sign(customer.id, body.purpose, body.consent_session_id)}
