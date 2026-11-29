"""Registry management API. Every route requires an administrator session.

The organization comes only from the authenticated administrator. Request models forbid unknown
fields, so a client cannot supply an organization. Security-sensitive endpoint fields
(`resource_context`, `request_schema`) can be set when an endpoint is registered but not changed
afterwards, until auditing and dependent-policy validation exist."""

import uuid
from collections.abc import Awaitable, Callable
from typing import TypeVar

from fastapi import APIRouter, Depends, Query, Request

from app.audit.service import AuditContext, audit, parse_request_id
from app.core.errors import ApiError
from app.core.transaction import transaction
from app.identity.admin_auth import AdminPrincipal
from app.identity.admin_deps import admin_mutation, current_admin
from app.identity.schemas import Strict
from app.services.enums import RiskLevel
from app.services.registry import RegistryError, RegistryService
from app.services.schemas import (
    EndpointCreate, EndpointRead, EndpointUpdate, ServiceCreate, ServiceRead, ServiceUpdate,
)

router = APIRouter(prefix="/api/v1/services", tags=["registry"])
T = TypeVar("T")


class EndpointManageUpdate(Strict):
    """Management-API subset of EndpointUpdate: nothing that changes what the gateway trusts."""

    enabled: bool | None = None
    risk_level: RiskLevel | None = None


def _registry(request: Request, session, principal: AdminPrincipal) -> RegistryService:
    return RegistryService(session, principal.organization_id, request.app.state.settings.merchanthub_base_url)


def _ctx(request: Request, principal: AdminPrincipal) -> AuditContext:
    return AuditContext("admin", principal.administrator_id, parse_request_id(getattr(request.state, "request_id", None)))


async def _call(awaitable: Awaitable[T]) -> T:
    try:
        return await awaitable
    except RegistryError as exc:
        raise ApiError(exc.code) from None


@router.post("", status_code=201, response_model=ServiceRead)
async def create_service(request: Request, body: ServiceCreate, principal: AdminPrincipal = Depends(admin_mutation)):
    async with transaction(request) as session:
        service = await _call(_registry(request, session, principal).create_service(body))
        await audit.record(session, _ctx(request, principal), organization_id=principal.organization_id,
                           event_type="registry.service_created", target_type="service", target_id=service.id,
                           metadata={"slug": service.slug})
        return ServiceRead.model_validate(service)


@router.get("", response_model=list[ServiceRead])
async def list_services(
    request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
    principal: AdminPrincipal = Depends(current_admin),
):
    async with transaction(request) as session:
        return [ServiceRead.model_validate(s) for s in await _call(_registry(request, session, principal).list_services(limit, offset))]


@router.get("/{service_id}", response_model=ServiceRead)
async def get_service(request: Request, service_id: uuid.UUID, principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        return ServiceRead.model_validate(await _call(_registry(request, session, principal).get_service(service_id)))


@router.patch("/{service_id}", response_model=ServiceRead)
async def update_service(
    request: Request, service_id: uuid.UUID, body: ServiceUpdate, principal: AdminPrincipal = Depends(admin_mutation)
):
    if not body.model_fields_set:
        raise ApiError("validation_error")
    async with transaction(request) as session:
        service = await _call(_registry(request, session, principal).update_service(service_id, body))
        await audit.record(session, _ctx(request, principal), organization_id=principal.organization_id,
                           event_type="registry.service_updated", target_type="service", target_id=service.id,
                           metadata={"slug": service.slug, "fields": ",".join(sorted(body.model_fields_set))})
        return ServiceRead.model_validate(service)


@router.post("/{service_id}/endpoints", status_code=201, response_model=EndpointRead)
async def create_endpoint(
    request: Request, service_id: uuid.UUID, body: EndpointCreate, principal: AdminPrincipal = Depends(admin_mutation)
):
    async with transaction(request) as session:
        endpoint = await _call(_registry(request, session, principal).create_endpoint(service_id, body))
        await audit.record(session, _ctx(request, principal), organization_id=principal.organization_id,
                           event_type="registry.endpoint_created", target_type="endpoint", target_id=endpoint.id,
                           metadata={"service_id": str(service_id), "operation_id": endpoint.operation_id})
        return EndpointRead.model_validate(endpoint)


@router.get("/{service_id}/endpoints")  # EndpointRead fields plus the read-only execution_control
async def list_endpoints(
    request: Request, service_id: uuid.UUID, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
    principal: AdminPrincipal = Depends(current_admin),
):
    async with transaction(request) as session:
        rows = await _call(_registry(request, session, principal).list_endpoints(service_id, limit, offset))
        controls = {}
        if rows:
            from sqlalchemy import select
            from app.delegation.models import EndpointControl
            controls = {c.endpoint_id: c for c in await session.scalars(select(EndpointControl).where(
                EndpointControl.organization_id == principal.organization_id, EndpointControl.endpoint_id.in_([e.id for e in rows])))}
        result = []
        for e in rows:
            c = controls.get(e.id)
            item = EndpointRead.model_validate(e).model_dump(mode="json")
            # Read-only, trusted execution controls (created by the seed; there is no API to change them).
            item["execution_control"] = None if c is None else {
                "requires_task": c.requires_task, "budget_field": c.budget_field, "no_effect_statuses": list(c.no_effect_statuses)}
            result.append(item)
        return result


@router.get("/{service_id}/endpoints/{endpoint_id}", response_model=EndpointRead)
async def get_endpoint(
    request: Request, service_id: uuid.UUID, endpoint_id: uuid.UUID, principal: AdminPrincipal = Depends(current_admin)
):
    async with transaction(request) as session:
        return EndpointRead.model_validate(await _call(_registry(request, session, principal).get_endpoint(service_id, endpoint_id)))


@router.patch("/{service_id}/endpoints/{endpoint_id}", response_model=EndpointRead)
async def update_endpoint(
    request: Request, service_id: uuid.UUID, endpoint_id: uuid.UUID, body: EndpointManageUpdate,
    principal: AdminPrincipal = Depends(admin_mutation),
):
    if not body.model_fields_set:
        raise ApiError("validation_error")
    async with transaction(request) as session:
        update = EndpointUpdate(**body.model_dump(exclude_unset=True))
        endpoint = await _call(_registry(request, session, principal).update_endpoint(service_id, endpoint_id, update))
        await audit.record(session, _ctx(request, principal), organization_id=principal.organization_id,
                           event_type="registry.endpoint_updated", target_type="endpoint", target_id=endpoint.id,
                           metadata={"service_id": str(service_id), "operation_id": endpoint.operation_id,
                                     "fields": ",".join(sorted(body.model_fields_set))})
        return EndpointRead.model_validate(endpoint)
