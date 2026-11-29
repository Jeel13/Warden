"""Credential purposes and parent-authority checks in the authenticator."""

import uuid

import pytest
from sqlalchemy import text

from app.core.database import create_session_factory
from app.identity.authenticator import AgentAuthenticationError, authenticate_agent
from app.identity.tokens import hash_token, new_agent_token
from tests.integration.conftest import issue_credential, register_agent

pytestmark = pytest.mark.integration


async def reason(engine, token):
    async with create_session_factory(engine)() as s:
        with pytest.raises(AgentAuthenticationError) as info:
            await authenticate_agent(s, f"Bearer {token}")
    return info.value.reason


async def principal(engine, token):
    async with create_session_factory(engine)() as s:
        return await authenticate_agent(s, f"Bearer {token}")


async def test_admin_issued_credentials_get_the_identity_purpose(make_tenant, engine):
    t = await make_tenant()
    ind = await issue_credential(t, (await register_agent(t, "independent"))["id"])
    dele = await issue_credential(t, (await register_agent(t, "delegated"))["id"])
    assert (ind["purpose"], dele["purpose"]) == ("independent", "bootstrap")
    assert (await principal(engine, ind["token"])).purpose == "independent"
    p = await principal(engine, dele["token"])
    assert (p.purpose, p.delegation_id, p.task_grant_id) == ("bootstrap", None, None)


async def test_the_admin_api_cannot_issue_delegated_or_task_credentials(make_tenant):
    t = await make_tenant()
    agent = await register_agent(t, "delegated")
    for body in ({"purpose": "delegated"}, {"purpose": "task"}, {"delegation_id": str(uuid.uuid4())}, {"task_grant_id": str(uuid.uuid4())}):
        r = await t.post(f"/api/v1/agents/{agent['id']}/credentials", body)
        assert r.status_code == 422, body


async def test_purpose_and_agent_type_must_agree(make_tenant, engine):
    t = await make_tenant()
    ind = await issue_credential(t, (await register_agent(t, "independent"))["id"])
    dele = await issue_credential(t, (await register_agent(t, "delegated"))["id"])
    async with engine.begin() as c:  # simulate a corrupted row: a delegated agent holding an independent credential
        await c.execute(text("update credentials set purpose = 'independent' where id = :i"), {"i": uuid.UUID(dele["id"])})
        await c.execute(text("update credentials set purpose = 'bootstrap' where id = :i"), {"i": uuid.UUID(ind["id"])})
    assert await reason(engine, dele["token"]) == "purpose_mismatch"
    assert await reason(engine, ind["token"]) == "purpose_mismatch"


async def make_delegation(engine, tenant, agent_id, *, expires="1 hour", status="active"):
    """A raw delegation row for authenticator-only checks (end-to-end flows use the real consent APIs)."""
    org = tenant.org_id
    ids = {k: uuid.uuid4() for k in ("svc", "user", "cs", "deleg")}
    boot = await issue_credential(tenant, agent_id)
    async with engine.begin() as c:
        await c.execute(text("insert into services (id, organization_id, name, slug, upstream_base_url, auth_config) values (:i,:o,'S',:s,'http://x','{}')"),
                        {"i": ids["svc"], "o": org, "s": f"s-{ids['svc'].hex[:8]}"})
        await c.execute(text("insert into external_users (id, organization_id, issuer, subject) values (:i,:o,'iss',:sub)"), {"i": ids["user"], "o": org, "sub": "c" + ids["user"].hex[:8]})
        await c.execute(text("insert into consent_sessions (id, organization_id, agent_id, credential_id, service_id, scope, scope_hash, requested_ttl_seconds, "
                             "status, external_user_id, expires_at) values (:i,:o,:a,:c,:s,'{}',:h,3600,'exchanged',:u, now() + interval '1 hour')"),
                        {"i": ids["cs"], "o": org, "a": uuid.UUID(agent_id), "c": uuid.UUID(boot["id"]), "s": ids["svc"], "h": "a" * 64, "u": ids["user"]})
        await c.execute(text(f"insert into delegations (id, organization_id, agent_id, service_id, external_user_id, consent_session_id, operations, "
                             f"resource_constraints, status, revoked_at, expires_at, created_at) values (:i,:o,:a,:s,:u,:c,'[]','{{}}',cast(:st as text), "
                             f"case when cast(:st as text) = 'revoked' then now() end, now() + interval '{expires}', now() - interval '2 hours')"),
                        {"i": ids["deleg"], "o": org, "a": uuid.UUID(agent_id), "s": ids["svc"], "u": ids["user"], "c": ids["cs"], "st": status})
    return ids


async def child_credential(engine, tenant, agent_id, purpose, delegation_id, task_id=None, expires="30 minutes"):
    token = new_agent_token()
    async with engine.begin() as c:
        await c.execute(text(f"insert into credentials (organization_id, agent_id, token_hash, expires_at, purpose, delegation_id, task_grant_id, created_at) "
                             f"values (:o, :a, :h, now() + interval '{expires}', :p, :d, :t, now() - interval '1 hour')"),
                        {"o": tenant.org_id, "a": uuid.UUID(agent_id), "h": hash_token(token), "p": purpose, "d": delegation_id, "t": task_id})
    return token


async def test_parent_delegation_state_is_enforced_on_every_request(make_tenant, engine):
    t = await make_tenant()
    agent = await register_agent(t, "delegated")
    ids = await make_delegation(engine, t, agent["id"])
    token = await child_credential(engine, t, agent["id"], "delegated", ids["deleg"])
    p = await principal(engine, token)
    assert (p.purpose, p.delegation_id) == ("delegated", ids["deleg"])
    async with engine.begin() as c:
        await c.execute(text("update delegations set status = 'revoked', revoked_at = now() where id = :i"), {"i": ids["deleg"]})
    assert await reason(engine, token) == "parent_inactive"


async def test_an_expired_parent_invalidates_the_child_even_if_the_child_has_not_expired(make_tenant, engine):
    t = await make_tenant()
    agent = await register_agent(t, "delegated")
    ids = await make_delegation(engine, t, agent["id"], expires="-1 minute")
    token = await child_credential(engine, t, agent["id"], "delegated", ids["deleg"], expires="30 minutes")
    assert await reason(engine, token) == "parent_inactive"


async def test_task_credentials_need_an_active_task_of_the_same_delegation(make_tenant, engine):
    t = await make_tenant()
    agent = await register_agent(t, "delegated")
    ids = await make_delegation(engine, t, agent["id"])
    other = await make_delegation(engine, t, agent["id"])
    task = uuid.uuid4()
    async with engine.begin() as c:
        await c.execute(text("insert into task_grants (id, organization_id, agent_id, delegation_id, service_id, operations, resource_constraints, "
                             "expires_at, created_at) values (:i,:o,:a,:d,:s,'[]','{}', now() + interval '10 minutes', now() - interval '1 minute')"),
                        {"i": task, "o": t.org_id, "a": uuid.UUID(agent["id"]), "d": ids["deleg"], "s": ids["svc"]})
    token = await child_credential(engine, t, agent["id"], "task", ids["deleg"], task, expires="5 minutes")
    assert (await principal(engine, token)).task_grant_id == task
    mismatched = await child_credential(engine, t, agent["id"], "task", other["deleg"], task, expires="5 minutes")
    assert await reason(engine, mismatched) == "parent_inactive"
    for update in ("status = 'completed', completed_at = now()", "status = 'revoked', revoked_at = now()", "expires_at = now() - interval '1 second'"):
        async with engine.begin() as c:
            await c.execute(text("update task_grants set status = 'active', expires_at = now() + interval '10 minutes' where id = :i"), {"i": task})
            await c.execute(text(f"update task_grants set {update} where id = :i"), {"i": task})
        assert await reason(engine, token) == "parent_inactive", update
