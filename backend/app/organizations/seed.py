from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.organizations.models import Organization

DEMO_ORG_SLUG = "merchanthub-demo"
DEMO_ORG_NAME = "MerchantHub Demo"


async def seed_demo_organization(session: AsyncSession) -> bool:
    """Insert the demo organization if absent. Returns True if a row was created."""
    stmt = (
        insert(Organization)
        .values(slug=DEMO_ORG_SLUG, name=DEMO_ORG_NAME)
        .on_conflict_do_nothing(index_elements=["slug"])
        .returning(Organization.id)
    )
    created = (await session.execute(stmt)).scalar_one_or_none() is not None
    await session.commit()
    return created
