"""Visitor routes of the hosted judge demonstration. Mounted only when DEMO_ENABLED is true.

Every route authenticates the visitor cookie (never an administrator, agent or customer principal) and reads or acts
only on the current session's own records (`app.demo.evidence`). There is no route that accepts a path, method, body,
credential or identifier to forward: steps are a fixed enum and decisions accept only IDs this session created."""
import uuid
from typing import Literal
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from app.core.errors import ApiError
from app.core.strictbody import read_model
from app.demo import evidence
from app.demo.deps import cookie_attributes, cookie_name, current_visitor, current_visitor_quiet, request_id, visitor_mutation
from app.demo.models import DemoSession
from app.demo.runner import ORDER, STEPS, plan
from app.demo.sessions import visitor_csrf_for
from app.identity.admin_deps import origin_allowed

router = APIRouter(prefix="/api/v1/demo", tags=["demo"])
NO_STORE = {"Cache-Control": "no-store"}
AGENTS = {
    "scout": {"name": "Inventory Scout", "agent_type": "independent", "client": "scripted demonstration client"},
    "assistant": {"name": "Shopping Assistant", "agent_type": "delegated", "client": "scripted demonstration client"},
}
StepName = Literal[tuple(ORDER)]  # type: ignore[valid-type]


class AcquireRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access_code: str = Field(min_length=1, max_length=128)


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


async def _scope(request: Request, session, row: DemoSession) -> evidence.Scope:
    operator = await request.app.state.demo._operator(session)
    return await evidence.scope_for(session, row, operator.administrator_id)


async def _view(request: Request, row: DemoSession) -> dict:
    demo = request.app.state.demo
    settings = request.app.state.settings
    entry = demo.vault.get(row.id, {})
    fixtures = row.fixtures or {}
    steps, next_step = [], None
    approvals: dict[str, dict | None] = {}
    if row.approval_ids:
        async with request.app.state.session_factory() as session:
            scope = await _scope(request, session, row)
            for approval_id in row.approval_ids:
                approvals[approval_id] = await evidence.approval_view(session, scope, uuid.UUID(approval_id))
    for step in STEPS:
        record = row.steps.get(step.id)
        if record is None:
            state = "ready" if next_step is None else "locked"
            next_step = next_step or step.id
        else:
            state = record["state"]
            if state != "done" and next_step is None:
                next_step = step.id
        item = {"id": step.id, "actor": step.actor, "decision": step.decision, "plan": plan(step.id, fixtures), "state": state}
        if record is not None:
            item.update({k: record[k] for k in ("calls", "approval_id", "output", "note", "task_id", "started_at",
                                                 "finished_at", "idempotency_key") if k in record})
            item["decision_record"] = record.get("decision")  # what the visitor decided and Warden's result
            if record.get("approval_id"):
                item["approval"] = approvals.get(record["approval_id"])
        steps.append(item)
    request_delegation = (row.steps.get("request_delegation") or {}).get("output") or {}
    return {
        "status": row.status, "expires_at": row.expires_at.isoformat(), "last_seen_at": row.last_seen_at.isoformat(),
        "idle_timeout_seconds": settings.demo_idle_seconds,
        "customer": {"username": (fixtures.get("customers") or {}).get("own"), "password": entry.get("customer_password")},
        "fixtures": {"customers": fixtures.get("customers"), "orders": fixtures.get("orders")},
        "agents": AGENTS, "consent_path": request_delegation.get("consent_path"),
        "delegation_id": str(row.delegation_id) if row.delegation_id else None,
        "steps": steps, "next_step": next_step, "completed": all(s["state"] == "done" for s in steps),
    }


@router.get("/availability")
async def availability(request: Request):
    return JSONResponse(await request.app.state.demo.availability(), headers=NO_STORE)


@router.post("/session", status_code=201)
async def acquire(request: Request):
    if not origin_allowed(request):  # the browser's exact origin: no cross-site acquisition
        raise ApiError("csrf_failed")
    body = await read_model(request, AcquireRequest)
    settings = request.app.state.settings
    row, token, _ = await request.app.state.demo.acquire(body.access_code, request_id(request))
    response = JSONResponse({**await _view(request, row), "csrf_token": visitor_csrf_for(token)}, status_code=201, headers=NO_STORE)
    response.set_cookie(cookie_name(settings.is_production), token, **cookie_attributes(settings.is_production, settings.demo_session_seconds))
    return response


@router.get("/session")
async def read_session(request: Request, row: DemoSession = Depends(current_visitor_quiet)):
    return JSONResponse({**await _view(request, row), "csrf_token": visitor_csrf_for(request.state.demo_token)}, headers=NO_STORE)


@router.post("/session/end", status_code=204)
async def end_session(request: Request, row: DemoSession = Depends(visitor_mutation)):
    await request.app.state.demo.end(row.id, "visitor_ended", request_id(request))
    response = Response(status_code=204, headers=NO_STORE)
    settings = request.app.state.settings
    response.delete_cookie(cookie_name(settings.is_production), path="/", secure=settings.is_production, httponly=True, samesite="strict")
    return response


# ------------------------------------------------------------------ fixed steps and decisions
@router.post("/steps/{step_id}")
async def run_step(request: Request, step_id: StepName, row: DemoSession = Depends(visitor_mutation)):
    await read_model(request, Empty) if await request.body() else None  # no parameters of any kind
    result = await request.app.state.demo.runner.run_step(row.id, step_id, request_id(request))
    return JSONResponse(result, headers=NO_STORE)


@router.post("/approvals/{approval_id}/{verb}")
async def decide(request: Request, approval_id: uuid.UUID, verb: Literal["approve", "reject"], row: DemoSession = Depends(visitor_mutation)):
    await read_model(request, Empty) if await request.body() else None  # the note is fixed server-side
    result = await request.app.state.demo.runner.decide(row.id, approval_id, verb, request_id(request))
    return JSONResponse(result, headers=NO_STORE)


# ------------------------------------------------------------------ session-scoped evidence
@router.get("/requests")
async def list_requests(request: Request, row: DemoSession = Depends(current_visitor)):
    async with request.app.state.session_factory() as session:
        return JSONResponse(await evidence.list_requests(session, await _scope(request, session, row)), headers=NO_STORE)


@router.get("/requests/{api_request_id}")
async def get_request(request: Request, api_request_id: uuid.UUID, row: DemoSession = Depends(current_visitor)):
    async with request.app.state.session_factory() as session:
        view = await evidence.request_view(session, await _scope(request, session, row), api_request_id)
    if view is None:
        raise ApiError("not_found")
    return JSONResponse(view, headers=NO_STORE)


@router.get("/approvals/{approval_id}")
async def get_approval(request: Request, approval_id: uuid.UUID, row: DemoSession = Depends(current_visitor)):
    async with request.app.state.session_factory() as session:
        view = await evidence.approval_view(session, await _scope(request, session, row), approval_id)
    if view is None:
        raise ApiError("not_found")
    return JSONResponse(view, headers=NO_STORE)


@router.get("/delegation")
async def get_delegation(request: Request, row: DemoSession = Depends(current_visitor)):
    async with request.app.state.session_factory() as session:
        view = await evidence.delegation_view(session, await _scope(request, session, row), row.delegation_id)
    return JSONResponse({"delegation": view}, headers=NO_STORE)


@router.get("/audit")
async def audit_events(request: Request, row: DemoSession = Depends(current_visitor)):
    async with request.app.state.session_factory() as session:
        return JSONResponse(await evidence.audit_events(session, await _scope(request, session, row)), headers=NO_STORE)
