import asyncio
import uuid

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import create_session_factory
from app.organizations.models import Organization
from app.services.models import Endpoint, Service
from app.services.registry import RegistryError, RegistryService
from app.services.schemas import EndpointCreate, EndpointUpdate, ResourceContext, ServiceCreate, ServiceUpdate

pytestmark = pytest.mark.integration

ORIGIN = "http://merchant-hub:9000"
AUTH = {"type": "bearer", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL"}
CTX = {"resource_type": "order", "id_param": "order_id", "context_path": "/internal/context/orders/{order_id}"}


def svc(slug="merchanthub", url=ORIGIN, **over):
    return ServiceCreate(name="MerchantHub", slug=slug, upstream_base_url=url, auth_config=AUTH, **over)


def ep(op="orders.read", method="GET", tmpl="/orders/{order_id}", risk="low", **over):
    return EndpointCreate(operation_id=op, method=method, path_template=tmpl, risk_level=risk, **over)


async def code(coro):
    with pytest.raises(RegistryError) as info:
        await coro
    return info.value.code


@pytest.fixture
async def db(engine):
    """A session inside an outer transaction that is rolled back after each test."""
    async with engine.connect() as conn:
        outer = await conn.begin()
        session = AsyncSession(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
        yield session
        await session.close()
        await outer.rollback()


async def make_org(session) -> uuid.UUID:
    org = Organization(slug=f"org-{uuid.uuid4().hex[:10]}", name="Org")
    session.add(org)
    await session.flush()
    return org.id


@pytest.fixture
async def reg(db):
    return RegistryService(db, await make_org(db), ORIGIN)


async def test_register_read_and_list(reg):
    service = await reg.create_service(svc())
    assert service.upstream_base_url == ORIGIN and service.enabled
    endpoint = await reg.create_endpoint(service.id, ep(resource_context=CTX))
    assert endpoint.route_signature == "GET /orders/{}"
    assert endpoint.resource_context["id_param"] == "order_id"
    assert (await reg.get_service(service.id)).id == service.id
    assert [e.id for e in await reg.list_endpoints(service.id)] == [endpoint.id]
    assert [s.id for s in await reg.list_services()] == [service.id]


async def test_organization_isolation(db, reg):
    other = RegistryService(db, await make_org(db), ORIGIN)
    service = await reg.create_service(svc())
    endpoint = await reg.create_endpoint(service.id, ep())
    assert await code(other.get_service(service.id)) == "not_found"
    assert await code(other.update_service(service.id, ServiceUpdate(enabled=False))) == "not_found"
    assert await code(other.create_endpoint(service.id, ep(op="x.read", tmpl="/x"))) == "not_found"
    assert await code(other.list_endpoints(service.id)) == "not_found"
    assert await code(other.get_endpoint(service.id, endpoint.id)) == "not_found"
    assert await code(other.update_endpoint(service.id, endpoint.id, EndpointUpdate(enabled=False))) == "not_found"
    assert await other.list_services() == []
    assert await other.get_service_by_slug("merchanthub") is None
    assert (await other.create_service(svc())).organization_id != service.organization_id  # slug reusable
    assert (await reg.get_endpoint(service.id, endpoint.id)).enabled is True


async def test_duplicate_slug(reg):
    await reg.create_service(svc())
    assert await code(reg.create_service(svc())) == "conflict_slug"


async def test_duplicate_operation_route_and_ambiguity(reg):
    s = await reg.create_service(svc())
    await reg.create_endpoint(s.id, ep())
    assert await code(reg.create_endpoint(s.id, ep(tmpl="/other/{id}"))) == "conflict_operation_id"
    assert await code(reg.create_endpoint(s.id, ep(op="b.read", tmpl="/orders/{id}"))) == "conflict_route"
    assert await code(reg.create_endpoint(s.id, ep(op="b.read", tmpl="/orders/export"))) == "ambiguous_route"
    await reg.create_endpoint(s.id, ep(op="b.delete", method="DELETE", tmpl="/orders/{order_id}"))
    await reg.create_endpoint(s.id, ep(op="b.tracking", tmpl="/orders/{order_id}/tracking"))


async def test_destination_restriction(reg):
    for url in ("http://evil.example", "http://merchant-hub:9001", "https://merchant-hub:9000",
                "http://user:pw@merchant-hub:9000", "http://merchant-hub:9000/path", "http://merchant-hub.evil:9000",
                "http://merchant-hub:9000?x=1", "http://127.0.0.1:9000", "file:///etc/passwd"):
        assert await code(reg.create_service(svc(url=url))) == "invalid_destination", url
    ok = await reg.create_service(svc(url="HTTP://Merchant-Hub:9000/"))
    assert ok.upstream_base_url == ORIGIN


async def test_update_and_disable(reg):
    s = await reg.create_service(svc())
    e = await reg.create_endpoint(s.id, ep(resource_context=CTX))
    created = e.updated_at
    s = await reg.update_service(s.id, ServiceUpdate(enabled=False, name="Renamed", timeout_ms=2000))
    assert (s.enabled, s.name, s.timeout_ms) == (False, "Renamed", 2000)
    e = await reg.update_endpoint(s.id, e.id, EndpointUpdate(enabled=False, risk_level="high", resource_context=None))
    assert (e.enabled, e.risk_level, e.resource_context) == (False, "high", None)
    assert e.updated_at >= created
    assert await code(reg.update_service(s.id, ServiceUpdate(enabled=None))) == "validation_error"


async def test_context_update_checked_against_endpoint_template(reg):
    s = await reg.create_service(svc())
    e = await reg.create_endpoint(s.id, ep(tmpl="/products", op="products.read"))
    update = EndpointUpdate(resource_context=ResourceContext(**CTX))
    assert await code(reg.update_endpoint(s.id, e.id, update)) == "validation_error"


async def test_pagination_limits(reg):
    assert await code(reg.list_services(limit=101)) == "validation_error"
    assert await code(reg.list_services(limit=0)) == "validation_error"
    assert await code(reg.list_services(offset=-1)) == "validation_error"


async def test_concurrent_conflicting_registrations_admit_one(engine):
    factory = create_session_factory(engine)
    async with factory() as s, s.begin():
        org = await make_org(s)
        service_id = (await RegistryService(s, org, ORIGIN).create_service(svc())).id

    async def register(op, tmpl):
        async with factory() as session, session.begin():
            await RegistryService(session, org, ORIGIN).create_endpoint(service_id, ep(op=op, tmpl=tmpl))

    try:
        results = await asyncio.gather(
            register("a.read", "/orders/{id}"), register("b.read", "/orders/export"), return_exceptions=True
        )
        failures = [r for r in results if isinstance(r, RegistryError)]
        assert len(failures) == 1 and failures[0].code == "ambiguous_route"
        assert sum(r is None for r in results) == 1
    finally:
        async with factory() as s, s.begin():
            await s.execute(delete(Endpoint).where(Endpoint.organization_id == org))
            await s.execute(delete(Service).where(Service.organization_id == org))
            await s.execute(delete(Organization).where(Organization.id == org))
