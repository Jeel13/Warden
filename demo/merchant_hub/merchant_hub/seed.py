"""Deterministic fictional data. Customers, orders and refunds persist in PostgreSQL; the catalog is static."""

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from merchant_hub.database import Customer, Order

PRODUCTS = [
    {"id": "prod_001", "name": "Trail Mug", "price_cents": 1800},
    {"id": "prod_002", "name": "Canvas Tote", "price_cents": 2400},
    {"id": "prod_003", "name": "Field Notebook", "price_cents": 1200},
    {"id": "prod_004", "name": "Enamel Pin Set", "price_cents": 900},
]
INVENTORY = [
    {"product_id": "prod_001", "quantity": 42},
    {"product_id": "prod_002", "quantity": 17},
    {"product_id": "prod_003", "quantity": 120},
    {"product_id": "prod_004", "quantity": 0},
]
CUSTOMERS = [
    {"id": "customer_001", "name": "Avery Example"},
    {"id": "customer_002", "name": "Blake Example"},
]
ORDERS = [
    {"id": 1042, "customer_id": "customer_001", "status": "delivered", "total_cents": 12000},
    {"id": 1043, "customer_id": "customer_001", "status": "shipped", "total_cents": 4500},
    {"id": 2045, "customer_id": "customer_002", "status": "delivered", "total_cents": 8900},
    {"id": 2046, "customer_id": "customer_002", "status": "processing", "total_cents": 3000},
]


async def seed(session: AsyncSession) -> None:
    """Insert missing rows. Never updates existing rows, so refunds survive a re-seed."""
    await session.execute(insert(Customer).values(CUSTOMERS).on_conflict_do_nothing())
    await session.execute(insert(Order).values(ORDERS).on_conflict_do_nothing())
    await session.commit()
