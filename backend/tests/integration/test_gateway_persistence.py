import time
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.audit.service import audit
from app.core.database import create_session_factory
from app.gateway.recorder import PersistenceFailure, RequestRecorder
from app.identity.authenticator import AgentPrincipal
from app.identity.enums import AgentType
from app.policies.domain import Decision, DecisionKind, Effect, MatchedRule
from tests.integration.conftest import issue_credential, register_agent

pytestmark = pytest.mark.integration


async def make_recorder(tenant, engine):
    agent = await register_agent(tenant)
    cred = await issue_credential(tenant, agent["id"])
    principal = AgentPrincipal(tenant.org_id, uuid.UUID(agent["id"]), uuid.UUID(cred["id"]), AgentType.INDEPENDENT, "independent")
    return RequestRecorder(create_session_factory(engine), uuid.uuid4(), principal, "GET", time.perf_counter()), principal


async def row(engine, rid):
    async with engine.connect() as c:
        return (await c.execute(text("select * from api_requests where id = :i"), {"i": rid})).one()


async def events(engine, rid):
    async with engine.connect() as c:
        return (await c.execute(text("select event_type, metadata, details from audit_events where target_id = :i order by created_at, id"), {"i": rid})).all()


ALLOW = Decision(DecisionKind.ALLOW, "allowed", "x", (MatchedRule("p1", 3, "open", Effect.ALLOW),))
DENY = Decision(DecisionKind.DENY, "explicit_deny", "x", (MatchedRule("p2", 1, "stop", Effect.DENY),))


async def test_begin_persists_an_early_row_with_nullable_later_columns(make_tenant, engine, migrated_database):
    t = await make_tenant()
    rec, p = await make_recorder(t, engine)
    await rec.begin()
    r = await row(engine, rec.request_id)
    assert (r.organization_id, r.agent_id, r.credential_id, r.http_method) == (t.org_id, p.agent_id, p.credential_id, "GET")
    assert r.execution_status == "not_dispatched" and r.completed_at is None and r.created_at is not None
    assert (r.service_id, r.endpoint_id, r.operation_id, r.decision, r.reason_code, r.evidence, r.upstream_status) == (None,) * 7


async def test_rejection_is_completed_and_audited(make_tenant, engine, migrated_database):
    t = await make_tenant()
    rec, _ = await make_recorder(t, engine)
    await rec.begin()
    await rec.reject("not_found", "service_disabled")
    r = await row(engine, rec.request_id)
    assert (r.error_code, r.reason_code, r.execution_status) == ("not_found", "service_disabled", "not_dispatched")
    assert r.completed_at is not None and r.latency_ms >= 0 and r.decision is None
    assert [e.event_type for e in await events(engine, rec.request_id)] == ["gateway.request_rejected"]


async def test_allow_persists_dispatch_intent_with_evidence_before_any_outcome(make_tenant, engine, migrated_database):
    t = await make_tenant()
    rec, _ = await make_recorder(t, engine)
    await rec.begin()
    rec.set_route(None, None, "products.read")
    await rec.decision(ALLOW, error_code=None)
    r = await row(engine, rec.request_id)
    assert (r.decision, r.reason_code, r.execution_status, r.completed_at) == ("ALLOW", "allowed", "dispatching", None)
    assert r.evidence == [{"policy_id": "p1", "policy_version": 3, "rule_id": "open", "effect": "allow"}]
    ev = await events(engine, rec.request_id)
    assert [e.event_type for e in ev] == ["gateway.decision"] and ev[0].details == {"evidence": r.evidence}
    await rec.outcome("confirmed_response", upstream_status=200)
    r = await row(engine, rec.request_id)
    assert (r.execution_status, r.upstream_status) == ("confirmed_response", 200) and r.completed_at is not None


async def test_deny_is_completed_without_dispatch(make_tenant, engine, migrated_database):
    t = await make_tenant()
    rec, _ = await make_recorder(t, engine)
    await rec.begin()
    await rec.decision(DENY, error_code="access_denied")
    r = await row(engine, rec.request_id)
    assert (r.decision, r.execution_status, r.error_code, r.upstream_status) == ("DENY", "not_dispatched", "access_denied", None)
    assert r.completed_at is not None


@pytest.mark.parametrize("status,event", [("failed_pre_dispatch", "gateway.execution_failed"), ("unknown", "gateway.execution_unknown")])
async def test_failed_and_unknown_outcomes_never_carry_an_upstream_status(make_tenant, engine, migrated_database, status, event):
    t = await make_tenant()
    rec, _ = await make_recorder(t, engine)
    await rec.begin()
    await rec.decision(ALLOW, error_code=None)
    await rec.outcome(status, reason="timeout", error_code="upstream_timeout")
    r = await row(engine, rec.request_id)
    assert (r.execution_status, r.upstream_status, r.error_code) == (status, None, "upstream_timeout")
    assert (await events(engine, rec.request_id))[-1].event_type == event


async def test_database_rejects_inconsistent_states(make_tenant, engine, migrated_database):
    t = await make_tenant()
    rec, _ = await make_recorder(t, engine)
    await rec.begin()
    for sql in ("update api_requests set upstream_status = 200 where id = :i",                      # status without confirmation
                "update api_requests set execution_status = 'done' where id = :i",
                "update api_requests set decision = 'MAYBE' where id = :i",
                "update api_requests set execution_status = 'confirmed_response', upstream_status = 99 where id = :i",
                "update api_requests set latency_ms = -1 where id = :i"):
        with pytest.raises(IntegrityError):
            async with engine.begin() as c:
                await c.execute(text(sql), {"i": rec.request_id})
    assert (await row(engine, rec.request_id)).execution_status == "not_dispatched"


async def test_cross_organization_references_are_rejected(make_tenant, engine, migrated_database):
    a, b = await make_tenant(), await make_tenant()
    rec, p = await make_recorder(a, engine)
    with pytest.raises(IntegrityError):
        async with engine.begin() as c:
            await c.execute(text("insert into api_requests (id, organization_id, agent_id, credential_id, http_method) "
                                 "values (:i, :o, :a, :c, 'GET')"), {"i": uuid.uuid4(), "o": b.org_id, "a": p.agent_id, "c": p.credential_id})


async def test_decision_and_audit_commit_or_fail_together(make_tenant, engine, migrated_database, monkeypatch):
    t = await make_tenant()
    rec, _ = await make_recorder(t, engine)
    await rec.begin()

    async def broken(*a, **k):
        raise RuntimeError("audit down")

    monkeypatch.setattr(audit, "record", broken)
    with pytest.raises(PersistenceFailure):
        await rec.decision(ALLOW, error_code=None)
    monkeypatch.undo()
    r = await row(engine, rec.request_id)
    assert (r.decision, r.execution_status) == (None, "not_dispatched")  # no dispatch intent without its audit event
