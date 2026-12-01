"""Per-session fictional fixtures for the hosted judge demonstration (Specification 10).

Service-credential only (like every route), and only for Warden itself: never for delegated callers. Warden's
registry refuses `/internal` paths, so these routes are unreachable through the gateway. Each demonstration
session gets two new fictional customers and two new orders, so one session can never affect another."""
import re
import secrets
from fastapi import APIRouter, Path, Request
from sqlalchemy import func, select, text, update
from merchant_hub.database import Customer, Order
from merchant_hub.errors import HubError
from merchant_hub.passwords import hash_password

router = APIRouter()
PREFIX = Path(pattern=r"^d[0-9a-f]{8}$")
_PREFIX = re.compile(r"^d[0-9a-f]{8}$")


def _internal_only(request: Request) -> None:
    if request.headers.get("x-warden-customer-id") is not None:
        raise HubError(403, "forbidden", "Not available to delegated callers.")


@router.post("/internal/demo-fixtures/{prefix}", status_code=201)
async def create_fixtures(request: Request, prefix: str = PREFIX) -> dict:
    _internal_only(request)
    password = secrets.token_urlsafe(12)  # 16 characters, shown once to the session's visitor, stored as scrypt
    own, other = f"{prefix}_c1", f"{prefix}_c2"
    async with request.app.state.session_factory() as session, session.begin():
        if await session.scalar(select(func.count()).select_from(Customer).where(Customer.id.in_([own, other]))):
            raise HubError(409, "conflict", "Fixtures already exist.")
        session.add_all([
            Customer(id=own, name="Demo Customer A", password_hash=hash_password(password), status="active", refunds_enabled=True),
            Customer(id=other, name="Demo Customer B", password_hash=None, status="active", refunds_enabled=True),
        ])
        await session.flush()
        own_order = (await session.execute(text("select nextval('demo_order_seq')"))).scalar_one()
        other_order = (await session.execute(text("select nextval('demo_order_seq')"))).scalar_one()
        session.add_all([
            Order(id=own_order, customer_id=own, status="delivered", total_cents=12000),
            Order(id=other_order, customer_id=other, status="delivered", total_cents=8900),
        ])
    return {"customers": {"own": own, "other": other}, "orders": {"own": own_order, "other": other_order},
            "own_customer_password": password}


@router.post("/internal/demo-fixtures/{prefix}/suspend")
async def suspend_fixtures(request: Request, prefix: str = PREFIX) -> dict:
    """Idempotent. Suspended customers cannot sign in and have no entitlements."""
    _internal_only(request)
    assert _PREFIX.fullmatch(prefix)
    async with request.app.state.session_factory() as session, session.begin():
        result = await session.execute(update(Customer).where(Customer.id.in_([f"{prefix}_c1", f"{prefix}_c2"]))
                                       .values(status="suspended"))
    return {"suspended": result.rowcount}
