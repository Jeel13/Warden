"""Organization-scoped endpoint lookup. Loads registry rows and calls the pure resolver."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.models import Endpoint, Service
from app.services.resolver import EndpointDefinition, ResolutionError, ResolvedEndpoint, resolve


async def resolve_for_service(
    session: AsyncSession, organization_id: uuid.UUID, service_slug: str, method: str, path: str
) -> ResolvedEndpoint:
    """Resolve `method path` against one service of one organization.

    Raises ResolutionError. Reason codes are internal: the gateway decides what callers see.
    """
    service = await session.scalar(
        select(Service).where(Service.organization_id == organization_id, Service.slug == service_slug)
    )
    if service is None:
        raise ResolutionError("service_not_found")
    if not service.enabled:
        raise ResolutionError("service_disabled")
    rows = (await session.scalars(
        select(Endpoint).where(Endpoint.organization_id == organization_id, Endpoint.service_id == service.id)
    )).all()
    return resolve(
        [
            EndpointDefinition(
                endpoint_id=r.id, service_id=r.service_id, operation_id=r.operation_id, method=r.method,
                path_template=r.path_template, enabled=r.enabled, risk_level=r.risk_level,
                resource_context=r.resource_context, request_schema=r.request_schema,
            )
            for r in rows
        ],
        method,
        path,
    )
