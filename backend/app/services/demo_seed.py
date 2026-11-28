"""Demo registry data for MerchantHub. This is configuration passed through the generic registry;
no MerchantHub business logic lives in Warden."""

import uuid
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditContext, audit
from app.services.registry import RegistryService
from app.services.schemas import EndpointCreate, ServiceCreate

SERVICE_SLUG = "merchanthub"
AUTH = {"type": "bearer", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL"}
_ORDER_CTX = {"resource_type": "order", "id_param": "order_id", "context_path": "/internal/context/orders/{order_id}"}
_CUSTOMER_CTX = {
    "resource_type": "customer", "id_param": "customer_id", "context_path": "/internal/context/customers/{customer_id}",
}
_REFUND_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["amount_cents", "currency"],
    "properties": {
        "amount_cents": {"type": "integer", "minimum": 1, "maximum": 100_000_000},
        "currency": {"type": "string", "enum": ["USD"]},
        "reason": {"type": "string", "maxLength": 200},
    },
}


def _ep(op, method, template, risk, context=None, schema=None) -> dict:
    return {"operation_id": op, "method": method, "path_template": template, "risk_level": risk,
            "resource_context": context, "request_schema": schema}


ENDPOINTS = [
    _ep("products.read", "GET", "/products", "low"),
    _ep("inventory.read", "GET", "/inventory", "low"),
    _ep("orders.read", "GET", "/orders/{order_id}", "low", _ORDER_CTX),
    _ep("orders.tracking", "GET", "/orders/{order_id}/tracking", "low", _ORDER_CTX),
    _ep("orders.refund", "POST", "/orders/{order_id}/refund", "high", _ORDER_CTX, _REFUND_SCHEMA),
    _ep("orders.delete", "DELETE", "/orders/{order_id}", "high", _ORDER_CTX),
    _ep("customers.read", "GET", "/customers/{customer_id}", "medium", _CUSTOMER_CTX),
    _ep("reports.read", "GET", "/reports/revenue", "medium"),
]


@dataclass
class SeedReport:
    created: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    drift: list[str] = field(default_factory=list)


async def seed_merchanthub(session: AsyncSession, organization_id: uuid.UUID, origin: str) -> SeedReport:
    """Create missing records. Never modifies an existing record: differences are reported as drift."""
    report = SeedReport()
    system = AuditContext("system")
    registry = RegistryService(session, organization_id, origin)

    service = await registry.get_service_by_slug(SERVICE_SLUG)
    if service is None:
        service = await registry.create_service(ServiceCreate(
            name="MerchantHub", slug=SERVICE_SLUG, upstream_base_url=origin, auth_config=AUTH, timeout_ms=5000))
        report.created.append(f"service {SERVICE_SLUG}")
        await audit.record(session, system, organization_id=organization_id, event_type="registry.service_created",
                           target_type="service", target_id=service.id, metadata={"slug": SERVICE_SLUG})
    elif service.upstream_base_url != registry._allowed_origin or service.auth_config != AUTH:
        report.drift.append(f"service {SERVICE_SLUG}")
    else:
        report.unchanged.append(f"service {SERVICE_SLUG}")

    existing = {e.operation_id: e for e in await registry.list_endpoints(service.id, limit=100)}
    for definition in ENDPOINTS:
        data = EndpointCreate(**definition)
        row = existing.get(data.operation_id)
        if row is None:
            endpoint = await registry.create_endpoint(service.id, data)
            report.created.append(f"endpoint {data.operation_id}")
            await audit.record(session, system, organization_id=organization_id, event_type="registry.endpoint_created",
                               target_type="endpoint", target_id=endpoint.id,
                               metadata={"service_id": str(service.id), "operation_id": data.operation_id})
            continue
        expected = (
            data.method.value, data.path_template, data.risk_level.value,
            data.resource_context.model_dump() if data.resource_context else None,
            data.request_schema.to_stored() if data.request_schema else None,
        )
        actual = (row.method, row.path_template, row.risk_level, row.resource_context, row.request_schema)
        (report.unchanged if actual == expected else report.drift).append(f"endpoint {data.operation_id}")
    return report
