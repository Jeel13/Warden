"""Policy management API. Every route requires an administrator session; mutations also need origin and CSRF.

Bodies are parsed with the strict JSON parser (duplicate keys, non-finite numbers, size and depth are
rejected) before validation. The organization comes only from the session. There is no evaluation
endpoint and no delete."""

import uuid
from typing import TypeVar

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ValidationError

from app.audit.service import AuditContext, parse_request_id
from app.core.errors import ApiError
from app.core.transaction import transaction
from app.identity.admin_auth import AdminPrincipal
from app.identity.admin_deps import admin_mutation, current_admin
from app.policies.schemas import PolicyCreate, PolicyRead, PolicyUpdate, VersionBody
from app.policies.service import UNSET, PolicyService
from app.policies.strictjson import MAX_BYTES, StrictJsonError, loads_strict

router = APIRouter(prefix="/api/v1/policies", tags=["policies"])
M = TypeVar("M", bound=BaseModel)


async def _body(request: Request, model: type[M]) -> M:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise ApiError("validation_error")
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_BYTES):
        raise ApiError("validation_error")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BYTES:
            raise ApiError("validation_error")
        chunks.append(chunk)
    try:
        data = loads_strict(b"".join(chunks))
        return model.model_validate(data)
    except (StrictJsonError, ValidationError):
        raise ApiError("validation_error") from None


def _service(session, principal: AdminPrincipal) -> PolicyService:
    return PolicyService(session, principal.organization_id)  # organization from the session only


def _ctx(request: Request, principal: AdminPrincipal) -> AuditContext:
    return AuditContext("admin", principal.administrator_id, parse_request_id(getattr(request.state, "request_id", None)))


@router.post("", status_code=201, response_model=PolicyRead)
async def create_policy(request: Request, principal: AdminPrincipal = Depends(admin_mutation)):
    body = await _body(request, PolicyCreate)
    async with transaction(request) as session:
        row = await _service(session, principal).create(
            service_id=body.service_id, name=body.name, description=body.description, target=body.target,
            rules=body.rules, ctx=_ctx(request, principal), created_by=principal.administrator_id)
        return PolicyRead.model_validate(row)


@router.get("", response_model=list[PolicyRead])
async def list_policies(
    request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
    service_id: uuid.UUID | None = None, principal: AdminPrincipal = Depends(current_admin),
):
    async with transaction(request) as session:
        return [PolicyRead.model_validate(r) for r in await _service(session, principal).list_policies(limit, offset, service_id)]


@router.get("/{policy_id}", response_model=PolicyRead)
async def get_policy(request: Request, policy_id: uuid.UUID, principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        return PolicyRead.model_validate(await _service(session, principal).get(policy_id))


@router.patch("/{policy_id}", response_model=PolicyRead)
async def update_policy(request: Request, policy_id: uuid.UUID, principal: AdminPrincipal = Depends(admin_mutation)):
    body = await _body(request, PolicyUpdate)
    fields = body.model_fields_set - {"expected_version"}
    if not fields or ("name" in fields and body.name is None):
        raise ApiError("validation_error")
    changes = {f: getattr(body, f) for f in fields}
    if ("target" in changes and changes["target"] is None) or ("rules" in changes and changes["rules"] is None):
        raise ApiError("invalid_policy", detail=("target" if "target" in changes and changes["target"] is None else "rules") + ": must be provided")
    async with transaction(request) as session:
        row = await _service(session, principal).update(
            policy_id, body.expected_version, _ctx(request, principal),
            name=changes.get("name", UNSET), description=changes.get("description", UNSET),
            target=changes.get("target", UNSET), rules=changes.get("rules", UNSET))
        return PolicyRead.model_validate(row)


def _toggle(path: str, enabled: bool) -> None:
    @router.post(f"/{{policy_id}}/{path}", response_model=PolicyRead, name=f"policy_{path}")
    async def handler(request: Request, policy_id: uuid.UUID, principal: AdminPrincipal = Depends(admin_mutation)):
        body = await _body(request, VersionBody)
        async with transaction(request) as session:
            row = await _service(session, principal).set_enabled(policy_id, enabled, body.expected_version, _ctx(request, principal))
            return PolicyRead.model_validate(row)


_toggle("disable", False)
_toggle("enable", True)
