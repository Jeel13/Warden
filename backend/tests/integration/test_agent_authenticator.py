"""The reusable authenticator, exercised through a test-only application that uses the real dependency."""

import pytest
from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.identity.authenticator import AgentAuthenticationError, AgentPrincipal, agent_principal, authenticate_agent
from app.core.database import create_session_factory
from app.identity.enums import AgentType
from app.main import create_app
from tests.integration.conftest import issue_credential, register_agent

pytestmark = pytest.mark.integration
A = "/api/v1/agents"


@pytest.fixture
async def probe(settings, engine, migrated_database):
    """A copy of the application with one extra, test-only route. It never exists in production code."""
    app = create_app(settings, engine)

    @app.get("/_test/whoami")
    async def whoami(principal: AgentPrincipal = Depends(agent_principal)):
        return {"org": str(principal.organization_id), "agent": str(principal.agent_id),
                "credential": str(principal.credential_id), "type": principal.agent_type.value}

    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://localhost") as c:
        yield c


async def whoami(probe, token=None, headers=None):
    h = dict(headers or {})
    if token is not None:
        h["Authorization"] = f"Bearer {token}"
    return await probe.get("/_test/whoami", headers=h)


async def test_valid_credential_returns_a_typed_principal(make_tenant, probe):
    t = await make_tenant()
    agent = await register_agent(t, "independent")
    cred = await issue_credential(t, agent["id"])
    r = await whoami(probe, cred["token"])
    assert r.status_code == 200
    assert r.json() == {"org": str(t.org_id), "agent": agent["id"], "credential": cred["id"], "type": "independent"}


async def test_delegated_credential_identifies_the_agent_only(make_tenant, probe, engine):
    t = await make_tenant()
    agent = await register_agent(t, "delegated")
    cred = await issue_credential(t, agent["id"])
    r = await whoami(probe, cred["token"])
    assert r.json()["type"] == "delegated" and set(r.json()) == {"org", "agent", "credential", "type"}  # no customer authority
    async with engine.connect() as c:
        tables = {x[0] for x in await c.execute(text("select tablename from pg_tables where schemaname='public'"))}
        approvals = (await c.execute(text("select count(*) from approvals where organization_id = :o"), {"o": t.org_id})).scalar_one()
    assert "tasks" not in tables and approvals == 0  # Specification 07 adds the table; a credential alone creates nothing


async def test_revocation_takes_effect_on_the_very_next_request(make_tenant, probe):
    t = await make_tenant()
    agent = await register_agent(t)
    keep, drop = await issue_credential(t, agent["id"]), await issue_credential(t, agent["id"])
    assert (await whoami(probe, drop["token"])).status_code == 200
    assert (await whoami(probe, drop["token"])).status_code == 200
    assert (await t.post(f"{A}/{agent['id']}/credentials/{drop['id']}/revoke")).status_code == 200
    assert (await whoami(probe, drop["token"])).status_code == 401  # no cache delays it
    assert (await whoami(probe, keep["token"])).status_code == 200  # other credentials unaffected


async def test_suspension_and_reactivation_apply_immediately(make_tenant, probe):
    t = await make_tenant()
    agent = await register_agent(t)
    cred = await issue_credential(t, agent["id"])
    assert (await whoami(probe, cred["token"])).status_code == 200
    await t.post(f"{A}/{agent['id']}/suspend")
    assert (await whoami(probe, cred["token"])).status_code == 401
    await t.post(f"{A}/{agent['id']}/reactivate")
    assert (await whoami(probe, cred["token"])).status_code == 200
    await t.post(f"{A}/{agent['id']}/revoke")
    assert (await whoami(probe, cred["token"])).status_code == 401
    await t.post(f"{A}/{agent['id']}/reactivate")  # terminal: refused, and still rejected
    assert (await whoami(probe, cred["token"])).status_code == 401


async def test_expiry_applies_immediately(make_tenant, probe, engine):
    t = await make_tenant()
    cred = await issue_credential(t, (await register_agent(t))["id"])
    assert (await whoami(probe, cred["token"])).status_code == 200
    async with engine.begin() as c:
        await c.execute(text("update credentials set created_at = now() - interval '2 hours', "
                             "expires_at = now() - interval '1 second' where id = :i"), {"i": cred["id"]})
    assert (await whoami(probe, cred["token"])).status_code == 401


async def test_all_failures_look_the_same_externally(make_tenant, probe):
    t = await make_tenant()
    cred = await issue_credential(t, (await register_agent(t))["id"])
    await t.post(f"{A}/{(await t.client.get(A)).json()[0]['id']}/suspend")
    attempts = [
        await whoami(probe),  # no header
        await whoami(probe, "wda_" + "A" * 43),  # well-formed but unknown
        await whoami(probe, "not-a-token"),
        await whoami(probe, cred["token"]),  # suspended agent
        await probe.get("/_test/whoami", headers={"Authorization": f"Basic {cred['token']}"}),
        await probe.get("/_test/whoami", headers={"Authorization": f"Bearer {cred['token']} extra"}),
        await probe.get("/_test/whoami", headers=[("Authorization", f"Bearer {cred['token']}"), ("Authorization", "Bearer x")]),
    ]
    assert {r.status_code for r in attempts} == {401}
    assert {(r.json()["error"]["code"], r.json()["error"]["message"]) for r in attempts} == {("invalid_credential", "Invalid credential.")}
    assert all(r.headers["www-authenticate"] == "Bearer" for r in attempts)


async def test_internal_reasons_are_precise(make_tenant, engine):
    t = await make_tenant()
    agent = await register_agent(t)
    live, expired, revoked = [await issue_credential(t, agent["id"]) for _ in range(3)]
    await t.post(f"{A}/{agent['id']}/credentials/{revoked['id']}/revoke")
    async with engine.begin() as c:
        await c.execute(text("update credentials set created_at = now() - interval '2 hours', "
                             "expires_at = now() - interval '1 hour' where id = :i"), {"i": expired["id"]})
    async with create_session_factory(engine)() as s:
        async def reason(header):
            with pytest.raises(AgentAuthenticationError) as info:
                await authenticate_agent(s, header)
            return info.value.reason
        assert (await authenticate_agent(s, f"Bearer {live['token']}")).agent_type is AgentType.INDEPENDENT
        assert await reason(f"Bearer {revoked['token']}") == "revoked"
        assert await reason(f"Bearer {expired['token']}") == "expired"
        assert await reason("Bearer wda_" + "B" * 43) == "unknown"
        assert await reason(None) == "malformed" and await reason("Bearer nope") == "malformed"
        await t.post(f"{A}/{agent['id']}/suspend")
        assert await reason(f"Bearer {live['token']}") == "agent_inactive"


async def test_administrator_sessions_and_agent_credentials_are_not_interchangeable(make_tenant, probe, new_client):
    t = await make_tenant()
    cred = await issue_credential(t, (await register_agent(t))["id"])
    session_token = t.client.cookies.get("warden_session")
    # an administrator session token is not an agent credential
    assert (await whoami(probe, session_token)).status_code == 401
    # an agent credential is not an administrator session: not as a bearer, not as the cookie
    c = new_client()
    assert (await c.get("/api/v1/agents", headers={"Authorization": f"Bearer {cred['token']}"})).status_code == 401
    c.cookies.set("warden_session", cred["token"])
    assert (await c.get("/api/v1/agents")).status_code == 401
    assert (await c.post("/api/v1/agents", json={"name": "x", "agent_type": "independent"})).status_code == 401


async def test_credentials_do_not_cross_organizations(make_tenant, probe):
    a, b = await make_tenant(), await make_tenant()
    cred_a = await issue_credential(a, (await register_agent(a))["id"])
    principal = (await whoami(probe, cred_a["token"])).json()
    assert principal["org"] == str(a.org_id) and principal["org"] != str(b.org_id)
