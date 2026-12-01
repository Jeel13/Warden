"""Session-scoped evidence for visitors (Specification 10, R2.6).

Visitors share the demo organization, so an organization filter is never enough. Every visitor read is limited to
records that provably belong to the current demonstration session, derived from identity rather than from lists the
browser could influence:
- the session's own agent credentials (issued at acquisition, IDs recorded in `credential_ids`);
- delegations of the session's own fictional customers (`<prefix>_c1`, `<prefix>_c2`), and their tasks;
- gateway requests and approvals made with those credentials or under those delegations;
- consent sessions started by the session's bootstrap credential;
- audit events about any of the above, or naming the session in `demo_session_id`.

Anything else, including records of earlier sessions whose identifiers are known, reads as "not found".
"""
import uuid
from dataclasses import dataclass
from sqlalchemy import false, or_, select
from app.approvals.models import Approval
from app.approvals.views import admin_view
from app.audit.models import AuditEvent
from app.core.listing import redact
from app.delegation import service as delegation_service
from app.delegation.models import BudgetReservation, ConsentSession, Delegation, ExternalUser, TaskGrant
from app.demo.models import DemoSession
from app.gateway.models import ApiRequest
from app.gateway.router_admin import _summary, _base, request_detail
from app.delegation.router_admin import _budget


@dataclass(frozen=True)
class Scope:
    organization_id: uuid.UUID
    session_id: uuid.UUID
    operator_id: uuid.UUID
    credential_ids: frozenset[uuid.UUID]
    delegation_ids: frozenset[uuid.UUID]

    def requests(self):
        """WHERE clause: gateway requests of this session only."""
        return or_(ApiRequest.credential_id.in_(self.credential_ids) if self.credential_ids else false(),
                   ApiRequest.delegation_id.in_(self.delegation_ids) if self.delegation_ids else false())

    def approvals(self):
        return or_(Approval.credential_id.in_(self.credential_ids) if self.credential_ids else false(),
                   Approval.delegation_id.in_(self.delegation_ids) if self.delegation_ids else false())


def fixture_subjects(row: DemoSession) -> tuple[str, str]:
    return f"{row.fixture_prefix}_c1", f"{row.fixture_prefix}_c2"


async def fixture_delegations(session, organization_id: uuid.UUID, row: DemoSession) -> list[Delegation]:
    """Every delegation of this session's fictional customers. Shared with cleanup."""
    return list((await session.scalars(
        select(Delegation).join(ExternalUser, ExternalUser.id == Delegation.external_user_id).where(
            Delegation.organization_id == organization_id, ExternalUser.organization_id == organization_id,
            ExternalUser.subject.in_(fixture_subjects(row))).order_by(Delegation.created_at))).all())


async def session_delegations(session, organization_id: uuid.UUID, row: DemoSession) -> list[Delegation]:
    """For cleanup: the fixture customers' delegations plus any delegation that came from a consent request started
    with this session's own bootstrap credential, whoever approved it. Authority must never outlive the session."""
    credentials = [uuid.UUID(e["credential_id"]) for e in row.credential_ids]
    by_consent = []
    if credentials:
        by_consent = list((await session.scalars(select(Delegation).join(
            ConsentSession, ConsentSession.id == Delegation.consent_session_id).where(
            Delegation.organization_id == organization_id, ConsentSession.organization_id == organization_id,
            ConsentSession.credential_id.in_(credentials)))).all())
    found = {d.id: d for d in [*await fixture_delegations(session, organization_id, row), *by_consent]}
    return list(found.values())


async def scope_for(session, row: DemoSession, operator_id: uuid.UUID) -> Scope:
    credentials = frozenset(uuid.UUID(e["credential_id"]) for e in row.credential_ids)
    delegations = frozenset(d.id for d in await fixture_delegations(session, row.organization_id, row))
    return Scope(row.organization_id, row.id, operator_id, credentials, delegations)


# ------------------------------------------------------------------ requests
async def list_requests(session, scope: Scope, limit: int = 100) -> list[dict]:
    rows = (await session.execute(_base().where(ApiRequest.organization_id == scope.organization_id, scope.requests())
                                  .order_by(ApiRequest.created_at, ApiRequest.id).limit(limit))).all()
    return [_summary(r) for r in rows]


async def request_view(session, scope: Scope, request_id: uuid.UUID) -> dict | None:
    return await request_detail(session, scope.organization_id, request_id, scope.requests())


async def gateway_record(session, scope: Scope, request_id: uuid.UUID) -> dict | None:
    """The stored decision of one of this session's gateway requests, exactly as recorded by the pipeline."""
    r = await session.scalar(select(ApiRequest).where(ApiRequest.id == request_id, ApiRequest.organization_id == scope.organization_id,
                                                      scope.requests()))
    if r is None:
        return None
    return {"request_id": str(r.id), "decision": r.decision, "reason_code": r.reason_code, "error_code": r.error_code,
            "execution_status": r.execution_status, "upstream_status": r.upstream_status, "operation_id": r.operation_id,
            "origin": r.origin}


# ------------------------------------------------------------------ approvals
def visitor_approval(view: dict, operator_id: uuid.UUID) -> dict:
    """The administrator view without administrator identities: the decider is named only as the demo operator."""
    decided_by = view.pop("decided_by", None)
    view["decided_by"] = None if decided_by is None else ("demo-operator" if decided_by == str(operator_id) else "administrator")
    return view


async def approval_view(session, scope: Scope, approval_id: uuid.UUID) -> dict | None:
    a = await session.scalar(select(Approval).where(Approval.id == approval_id, Approval.organization_id == scope.organization_id,
                                                    scope.approvals()))
    if a is None:
        return None
    return visitor_approval(await admin_view(session, a), scope.operator_id)


# ------------------------------------------------------------------ delegation and tasks
async def delegation_view(session, scope: Scope, delegation_id: uuid.UUID | None) -> dict | None:
    if delegation_id is None or delegation_id not in scope.delegation_ids:
        return None
    d = await session.scalar(select(Delegation).where(Delegation.id == delegation_id, Delegation.organization_id == scope.organization_id))
    if d is None:
        return None
    org = scope.organization_id
    view = _jsonable(await delegation_service.delegation_read(session, d))
    view["budget"] = await _budget(session, org, BudgetReservation.delegation_id, d.id, d.budget_cents, d.budget_used_cents)
    tasks = (await session.scalars(select(TaskGrant).where(TaskGrant.organization_id == org, TaskGrant.delegation_id == d.id)
                                   .order_by(TaskGrant.created_at, TaskGrant.id))).all()
    view["tasks"] = []
    for t in tasks:
        task = _jsonable(delegation_service.task_read(t))
        task["budget"] = await _budget(session, org, BudgetReservation.task_grant_id, t.id, t.budget_cents, t.budget_used_cents)
        view["tasks"].append(task)
    return view


# ------------------------------------------------------------------ audit
async def audit_events(session, scope: Scope, limit: int = 200) -> list[dict]:
    org = scope.organization_id
    request_ids = list((await session.scalars(select(ApiRequest.id).where(ApiRequest.organization_id == org, scope.requests()))).all())
    approval_ids = list((await session.scalars(select(Approval.id).where(Approval.organization_id == org, scope.approvals()))).all())
    task_ids = list((await session.scalars(select(TaskGrant.id).where(
        TaskGrant.organization_id == org, TaskGrant.delegation_id.in_(scope.delegation_ids) if scope.delegation_ids else false()))).all())
    consent_ids = list((await session.scalars(select(ConsentSession.id).where(
        ConsentSession.organization_id == org,
        ConsentSession.credential_id.in_(scope.credential_ids) if scope.credential_ids else false()))).all())
    targets = {scope.session_id, *scope.credential_ids, *scope.delegation_ids, *request_ids, *approval_ids, *task_ids, *consent_ids}
    events = (await session.scalars(select(AuditEvent).where(
        AuditEvent.organization_id == org,
        or_(AuditEvent.target_id.in_(targets), AuditEvent.request_id.in_(request_ids) if request_ids else false(),
            AuditEvent.event_metadata["demo_session_id"].astext == str(scope.session_id)))
        .order_by(AuditEvent.created_at, AuditEvent.event_type).limit(limit))).all()
    return [{"id": str(e.id), "event_type": e.event_type, "created_at": e.created_at.isoformat(), "actor_type": e.actor_type,
             "target_type": e.target_type, "target_id": str(e.target_id) if e.target_id else None,
             "metadata": redact(e.event_metadata)} for e in events]  # never actor_id: no administrator identities


def _jsonable(d: dict) -> dict:
    return {k: (v.isoformat() if hasattr(v, "isoformat") else str(v) if isinstance(v, uuid.UUID) else v) for k, v in d.items()}
