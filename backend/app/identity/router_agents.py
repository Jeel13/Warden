import uuid

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from app.audit.service import AuditContext, parse_request_id
from app.core.transaction import transaction
from app.identity.admin_auth import AdminPrincipal
from app.identity.admin_deps import admin_mutation, current_admin
from app.identity.agents import AgentService, to_read
from app.identity.schemas import AgentCreate, AgentRead, CredentialCreate, CredentialIssued, CredentialRead

router = APIRouter(prefix="/api/v1/agents", tags=["agents"])


def _service(request: Request, session, principal: AdminPrincipal) -> AgentService:
    s = request.app.state.settings
    return AgentService(
        session, principal.organization_id,  # the organization comes only from the authenticated administrator
        default_ttl_seconds=s.agent_credential_default_ttl_seconds, max_ttl_seconds=s.agent_credential_max_ttl_seconds,
    )


def _ctx(request: Request, principal: AdminPrincipal) -> AuditContext:
    return AuditContext("admin", principal.administrator_id, parse_request_id(getattr(request.state, "request_id", None)))


@router.post("", status_code=201, response_model=AgentRead)
async def register_agent(request: Request, body: AgentCreate, principal: AdminPrincipal = Depends(admin_mutation)):
    async with transaction(request) as session:
        return AgentRead.model_validate(await _service(request, session, principal).create(body, _ctx(request, principal)))


@router.get("", response_model=list[AgentRead])
async def list_agents(
    request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
    principal: AdminPrincipal = Depends(current_admin),
):
    async with transaction(request) as session:
        return [AgentRead.model_validate(a) for a in await _service(request, session, principal).list_agents(limit, offset)]


@router.get("/{agent_id}", response_model=AgentRead)
async def get_agent(request: Request, agent_id: uuid.UUID, principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        return AgentRead.model_validate(await _service(request, session, principal).get(agent_id))


def _transition_route(action: str) -> None:
    @router.post(f"/{{agent_id}}/{action}", response_model=AgentRead, name=f"agent_{action}")
    async def handler(request: Request, agent_id: uuid.UUID, principal: AdminPrincipal = Depends(admin_mutation)):
        async with transaction(request) as session:
            agent = await _service(request, session, principal).transition(agent_id, action, _ctx(request, principal))
            return AgentRead.model_validate(agent)


for _action in ("suspend", "reactivate", "revoke"):
    _transition_route(_action)


@router.post("/{agent_id}/credentials", status_code=201, response_model=CredentialIssued)
async def issue_credential(
    request: Request, agent_id: uuid.UUID, body: CredentialCreate, principal: AdminPrincipal = Depends(admin_mutation)
):
    async with transaction(request) as session:
        credential, token = await _service(request, session, principal).issue_credential(
            agent_id, body, _ctx(request, principal))
        payload = CredentialIssued(**to_read(credential).model_dump(), token=token)
    # The plaintext token is shown once. Make sure no cache keeps it.
    return JSONResponse(payload.model_dump(mode="json"), status_code=201, headers={"Cache-Control": "no-store"})


@router.get("/{agent_id}/credentials", response_model=list[CredentialRead])
async def list_credentials(request: Request, agent_id: uuid.UUID, principal: AdminPrincipal = Depends(current_admin)):
    async with transaction(request) as session:
        return [to_read(c) for c in await _service(request, session, principal).list_credentials(agent_id)]


@router.post("/{agent_id}/credentials/{credential_id}/revoke", response_model=CredentialRead)
async def revoke_credential(
    request: Request, agent_id: uuid.UUID, credential_id: uuid.UUID, principal: AdminPrincipal = Depends(admin_mutation)
):
    async with transaction(request) as session:
        return to_read(await _service(request, session, principal).revoke_credential(
            agent_id, credential_id, _ctx(request, principal)))
