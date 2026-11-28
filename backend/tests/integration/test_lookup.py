import pytest

from app.services.lookup import resolve_for_service
from app.services.registry import RegistryService
from app.services.resolver import ResolutionError
from app.services.schemas import EndpointUpdate, ServiceUpdate
from tests.integration.test_registry import CTX, ORIGIN, db, ep, make_org, svc  # noqa: F401

pytestmark = pytest.mark.integration


async def code(coro):
    with pytest.raises(ResolutionError) as info:
        await coro
    return info.value.code


async def test_resolution_is_scoped_to_the_organization_and_respects_disabled_state(db):  # noqa: F811
    org_a, org_b = await make_org(db), await make_org(db)
    a, b = RegistryService(db, org_a, ORIGIN), RegistryService(db, org_b, ORIGIN)
    service = await a.create_service(svc())
    refund = await a.create_endpoint(service.id, ep(op="orders.refund", method="POST", tmpl="/orders/{order_id}/refund", resource_context=CTX))
    await a.create_endpoint(service.id, ep(op="orders.read"))
    other_service = await b.create_service(svc())
    await b.create_endpoint(other_service.id, ep(op="orders.read", tmpl="/orders/{order_id}/b-only"))

    resolved = await resolve_for_service(db, org_a, "merchanthub", "POST", "/orders/1042/refund")
    assert resolved.operation_id == "orders.refund"
    assert resolved.path_params == {"order_id": "1042"}
    assert resolved.resource_context["context_path"] == "/internal/context/orders/{order_id}"
    assert resolved.endpoint_id == refund.id and resolved.service_id == service.id

    # Organization B has the same slug but different routes: no cross-organization resolution.
    assert await code(resolve_for_service(db, org_b, "merchanthub", "POST", "/orders/1042/refund")) == "operation_not_found"
    assert await code(resolve_for_service(db, org_a, "merchanthub", "GET", "/orders/1/b-only")) == "operation_not_found"
    assert await code(resolve_for_service(db, org_a, "missing", "GET", "/orders/1")) == "service_not_found"
    assert await code(resolve_for_service(db, org_a, "merchanthub", "GET", "/orders/%31")) == "invalid_path"

    await a.update_endpoint(service.id, refund.id, EndpointUpdate(enabled=False))
    assert await code(resolve_for_service(db, org_a, "merchanthub", "POST", "/orders/1/refund")) == "endpoint_disabled"
    await a.update_service(service.id, ServiceUpdate(enabled=False))
    assert await code(resolve_for_service(db, org_a, "merchanthub", "GET", "/orders/1")) == "service_disabled"
