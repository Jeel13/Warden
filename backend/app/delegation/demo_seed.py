"""Trusted execution controls for the MerchantHub demo. Created if missing, never modified (drift is reported)."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditContext, audit
from app.delegation.models import EndpointControl
from app.services.models import Endpoint, Service

# MerchantHub's refund contract: these statuses are returned before any mutation, so a reservation may be released.
REFUND_NO_EFFECT_STATUSES = [400, 401, 403, 404, 409, 413, 415, 422]
CONTROLS = {"orders.refund": {"requires_task": True, "budget_field": "amount_cents", "no_effect_statuses": REFUND_NO_EFFECT_STATUSES}}


async def seed_endpoint_controls(session: AsyncSession, organization_id: uuid.UUID, service_slug: str = "merchanthub") -> tuple[list[str], list[str], list[str]]:
    created, unchanged, drift = [], [], []
    service_id = await session.scalar(select(Service.id).where(Service.organization_id == organization_id, Service.slug == service_slug))
    if service_id is None:
        return created, unchanged, [f"service {service_slug} is missing"]
    for operation_id, wanted in CONTROLS.items():
        endpoint_id = await session.scalar(select(Endpoint.id).where(
            Endpoint.organization_id == organization_id, Endpoint.service_id == service_id, Endpoint.operation_id == operation_id))
        if endpoint_id is None:
            drift.append(f"endpoint {operation_id} is missing")
            continue
        row = await session.scalar(select(EndpointControl).where(EndpointControl.endpoint_id == endpoint_id))
        if row is None:
            row = EndpointControl(organization_id=organization_id, endpoint_id=endpoint_id, **wanted)
            session.add(row)
            await session.flush()
            await audit.record(session, AuditContext("system"), organization_id=organization_id, event_type="registry.control_created",
                               target_type="endpoint", target_id=endpoint_id, metadata={"operation_id": operation_id})
            created.append(f"control {operation_id}")
        elif (row.requires_task, row.budget_field, row.no_effect_statuses) != tuple(wanted.values()):
            drift.append(f"control {operation_id}")
        else:
            unchanged.append(f"control {operation_id}")
    return created, unchanged, drift
