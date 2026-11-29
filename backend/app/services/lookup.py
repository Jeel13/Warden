"""Organization-scoped endpoint lookup. Loads registry rows and calls the pure resolver."""

import uuid
from dataclasses import dataclass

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


@dataclass(frozen=True)
class ServiceSnapshot:
    id: uuid.UUID
    organization_id: uuid.UUID
    slug: str
    upstream_base_url: str
    timeout_ms: int


@dataclass(frozen=True)
class Route:
    service: ServiceSnapshot
    endpoint: ResolvedEndpoint
    endpoint_organization_id: uuid.UUID


async def resolve_route(
    session: AsyncSession, organization_id: uuid.UUID, service_slug: str, method: str, path: str
) -> Route:
    """Like `resolve_for_service`, but also returns the service snapshot the gateway needs (origin, timeout)
    and the organization recorded on the matched endpoint, so boundaries can be checked, not assumed."""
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
    resolved = resolve(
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
    row = next(r for r in rows if r.id == resolved.endpoint_id)
    return Route(
        ServiceSnapshot(service.id, service.organization_id, service.slug, service.upstream_base_url, service.timeout_ms),
        resolved, row.organization_id,
    )
