"""Organization-scoped registry operations.

Every query filters by `organization_id`. Another organization's records behave as missing.
Methods flush but never commit: the caller owns the transaction, so the row lock taken while
registering endpoints is held until the whole operation commits.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.urls import InvalidOrigin, normalize_origin
from app.services.models import Endpoint, Service
from app.services.paths import Literal as LiteralSegment, parse_template, route_signature, templates_overlap
from app.services.schemas import (
    EndpointCreate, EndpointUpdate, ServiceCreate, ServiceUpdate, validate_context_against_template,
)

MAX_PAGE_SIZE = 100

_CONSTRAINT_CODES = {
    "uq_services_org_slug": "conflict_slug",
    "uq_endpoints_service_operation": "conflict_operation_id",
    "uq_endpoints_service_route": "conflict_route",
}


class RegistryError(Exception):
    """Carries a stable reason code. Messages never include caller input."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _now() -> datetime:
    return datetime.now(UTC)


def _check_page(limit: int, offset: int) -> None:
    if not (1 <= limit <= MAX_PAGE_SIZE) or offset < 0:
        raise RegistryError("validation_error")


class RegistryService:
    def __init__(self, session: AsyncSession, organization_id: uuid.UUID, allowed_origin: str) -> None:
        self._session = session
        self._org = organization_id
        try:
            self._allowed_origin = normalize_origin(allowed_origin)
        except InvalidOrigin:
            raise RegistryError("invalid_destination") from None

    # ---- services ----
    async def create_service(self, data: ServiceCreate) -> Service:
        try:
            origin = normalize_origin(data.upstream_base_url)
        except InvalidOrigin:
            raise RegistryError("invalid_destination") from None
        if origin != self._allowed_origin:
            raise RegistryError("invalid_destination")
        service = Service(
            organization_id=self._org, name=data.name, slug=data.slug, upstream_base_url=origin,
            auth_config=data.auth_config.model_dump(), timeout_ms=data.timeout_ms,
        )
        await self._insert(service)
        return service

    async def list_services(self, limit: int = 50, offset: int = 0) -> list[Service]:
        _check_page(limit, offset)
        stmt = (select(Service).where(Service.organization_id == self._org)
                .order_by(Service.slug).limit(limit).offset(offset))
        return list((await self._session.scalars(stmt)).all())

    async def get_service(self, service_id: uuid.UUID) -> Service:
        service = await self._session.scalar(
            select(Service).where(Service.id == service_id, Service.organization_id == self._org)
        )
        if service is None:
            raise RegistryError("not_found")
        return service

    async def get_service_by_slug(self, slug: str) -> Service | None:
        return await self._session.scalar(
            select(Service).where(Service.slug == slug, Service.organization_id == self._org)
        )

    async def update_service(self, service_id: uuid.UUID, data: ServiceUpdate) -> Service:
        service = await self.get_service(service_id)
        for field in data.model_fields_set:
            value = getattr(data, field)
            if value is None:
                raise RegistryError("validation_error")
            setattr(service, field, value)
        service.updated_at = _now()
        await self._session.flush()
        return service

    # ---- endpoints ----
    @staticmethod
    def _check_destination(segments, resource_context) -> None:
        """Protected upstream routes are never reachable through the gateway (Specification 10).

        The first path segment must be a literal other than `internal`: a leading parameter could render to
        `/internal/...` at request time. Trusted context lookups must stay under `/internal/context/`, the only
        internal routes Warden itself calls, and are never registered as endpoints."""
        first = segments[0] if segments else None
        if not isinstance(first, LiteralSegment) or first.text.lower() == "internal":
            raise RegistryError("invalid_destination")
        if resource_context is not None:
            context_path = resource_context.context_path if hasattr(resource_context, "context_path") else resource_context.get("context_path")
            if not isinstance(context_path, str) or not context_path.startswith("/internal/context/"):
                raise RegistryError("invalid_destination")

    async def create_endpoint(self, service_id: uuid.UUID, data: EndpointCreate) -> Endpoint:
        # Lock the service row so concurrent registrations on one service are serialized.
        service = await self._session.scalar(
            select(Service).where(Service.id == service_id, Service.organization_id == self._org).with_for_update()
        )
        if service is None:
            raise RegistryError("not_found")
        segments = parse_template(data.path_template)
        self._check_destination(segments, data.resource_context)
        signature = route_signature(data.method.value, segments)
        existing = (await self._session.scalars(
            select(Endpoint).where(Endpoint.service_id == service.id, Endpoint.organization_id == self._org)
        )).all()
        for other in existing:
            if other.operation_id == data.operation_id:
                raise RegistryError("conflict_operation_id")
            if other.route_signature == signature:
                raise RegistryError("conflict_route")
            if other.method == data.method.value and templates_overlap(segments, parse_template(other.path_template)):
                raise RegistryError("ambiguous_route")
        endpoint = Endpoint(
            organization_id=self._org, service_id=service.id, operation_id=data.operation_id,
            method=data.method.value, path_template=data.path_template, route_signature=signature,
            resource_context=data.resource_context.model_dump() if data.resource_context else None,
            request_schema=data.request_schema.to_stored() if data.request_schema else None,
            risk_level=data.risk_level.value,
        )
        await self._insert(endpoint)
        return endpoint

    async def list_endpoints(self, service_id: uuid.UUID, limit: int = 50, offset: int = 0) -> list[Endpoint]:
        _check_page(limit, offset)
        await self.get_service(service_id)
        stmt = (select(Endpoint).where(Endpoint.service_id == service_id, Endpoint.organization_id == self._org)
                .order_by(Endpoint.operation_id).limit(limit).offset(offset))
        return list((await self._session.scalars(stmt)).all())

    async def get_endpoint(self, service_id: uuid.UUID, endpoint_id: uuid.UUID) -> Endpoint:
        endpoint = await self._session.scalar(
            select(Endpoint).where(
                Endpoint.id == endpoint_id, Endpoint.service_id == service_id, Endpoint.organization_id == self._org
            )
        )
        if endpoint is None:
            raise RegistryError("not_found")
        return endpoint

    async def update_endpoint(self, service_id: uuid.UUID, endpoint_id: uuid.UUID, data: EndpointUpdate) -> Endpoint:
        endpoint = await self.get_endpoint(service_id, endpoint_id)
        fields = data.model_fields_set
        if (fields & {"enabled", "risk_level"}) and (data.enabled is None and "enabled" in fields
                                                      or data.risk_level is None and "risk_level" in fields):
            raise RegistryError("validation_error")
        if "enabled" in fields:
            endpoint.enabled = data.enabled
        if "risk_level" in fields:
            endpoint.risk_level = data.risk_level.value
        if "resource_context" in fields:
            try:
                validate_context_against_template(data.resource_context, endpoint.path_template)
            except ValueError:
                raise RegistryError("validation_error") from None
            self._check_destination(parse_template(endpoint.path_template), data.resource_context)
            endpoint.resource_context = data.resource_context.model_dump() if data.resource_context else None
        if "request_schema" in fields:
            endpoint.request_schema = data.request_schema.to_stored() if data.request_schema else None
        endpoint.updated_at = _now()
        await self._session.flush()
        return endpoint

    # ---- helpers ----
    async def _insert(self, row: Service | Endpoint) -> None:
        """Insert in a savepoint so a constraint failure maps to a reason code without aborting the caller."""
        try:
            async with self._session.begin_nested():
                self._session.add(row)
                await self._session.flush()
        except IntegrityError as exc:
            name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            raise RegistryError(_CONSTRAINT_CODES.get(name, "validation_error")) from None
