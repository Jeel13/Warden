import re
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from merchant_hub.database import Customer, Order
from merchant_hub.errors import HubError
from merchant_hub.jsonbody import BodyError, read_json_object
from merchant_hub.refunds import IDEMPOTENCY_KEY, RefundRequest, execute_refund, refundable
from merchant_hub.seed import INVENTORY, PRODUCTS

router = APIRouter()
ORDER_ID = Path(pattern=r"^[1-9][0-9]{0,8}$")
CUSTOMER_ID = Path(pattern=r"^[a-z0-9_]{1,64}$")


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


def delegated_customer(request: Request) -> str | None:
    return request.state.customer_id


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
    return order_body(await load_order(session, order_id, delegated_customer(request)))


@router.get("/orders/{order_id}/tracking")
async def tracking(request: Request, order_id: str = ORDER_ID, session: AsyncSession = Depends(get_session)) -> dict:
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
