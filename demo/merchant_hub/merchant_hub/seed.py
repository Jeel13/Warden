"""Deterministic fictional data. Customers, orders and refunds persist in PostgreSQL; the catalog is static."""

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from merchant_hub.config import ConfigurationError, Settings
from merchant_hub.database import Customer, Order
from merchant_hub.passwords import hash_password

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


async def seed(session: AsyncSession, settings: Settings) -> None:
    """Insert missing rows and set demo passwords where none is set yet.

    Existing rows are otherwise never updated, so refunds and changed passwords survive a re-seed."""
    passwords = {
        "customer_001": settings.merchanthub_demo_customer_001_password,
        "customer_002": settings.merchanthub_demo_customer_002_password,
    }
    if any(p is None for p in passwords.values()):
        raise ConfigurationError("Invalid configuration: MERCHANTHUB_DEMO_CUSTOMER_00x_PASSWORD: required by seed")
    await session.execute(insert(Customer).values(CUSTOMERS).on_conflict_do_nothing())
    await session.execute(insert(Order).values(ORDERS).on_conflict_do_nothing())
    for customer_id, password in passwords.items():
        await session.execute(
            update(Customer).where(Customer.id == customer_id, Customer.password_hash.is_(None))
            .values(password_hash=hash_password(password.get_secret_value())))
    await session.commit()
