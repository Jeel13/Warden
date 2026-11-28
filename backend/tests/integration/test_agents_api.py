import uuid

import pytest
from sqlalchemy import text

from app.audit.service import audit
from tests.integration.conftest import ORIGIN, issue_credential, register_agent

pytestmark = pytest.mark.integration
A = "/api/v1/agents"
SOME = str(uuid.uuid4())

AGENT_ROUTES = [
    ("POST", A), ("GET", A), ("GET", f"{A}/{SOME}"),
    ("POST", f"{A}/{SOME}/suspend"), ("POST", f"{A}/{SOME}/reactivate"), ("POST", f"{A}/{SOME}/revoke"),
    ("POST", f"{A}/{SOME}/credentials"), ("GET", f"{A}/{SOME}/credentials"),
    ("POST", f"{A}/{SOME}/credentials/{SOME}/revoke"),
]


@pytest.mark.parametrize("method,path", AGENT_ROUTES)
async def test_every_agent_route_requires_an_administrator(new_client, method, path):
    r = await new_client().request(method, path, json={} if method == "POST" else None)
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("path", [f"{A}", f"{A}/{SOME}/suspend", f"{A}/{SOME}/credentials"])
async def test_mutations_need_csrf_and_origin(make_tenant, path):
    t = await make_tenant()
    body = {"name": "x", "agent_type": "independent"}
    t.client.headers.pop("Origin", None)  # send only the headers each case names
    no_csrf = await t.client.post(path, json=body, headers={"Origin": ORIGIN})
    no_origin = await t.client.post(path, json=body, headers={"X-CSRF-Token": t.csrf})
    assert no_csrf.status_code == 403 and no_origin.status_code == 403
    assert (await t.client.get(A)).json() == []  # nothing was created


async def test_registration_defaults_and_validation(make_tenant):
    t = await make_tenant()
    r = await t.post(A, {"name": "Inventory Scout", "description": "reads inventory", "agent_type": "independent"})
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "active" and body["agent_type"] == "independent"
    assert set(body) == {"id", "name", "description", "agent_type", "status", "created_at", "updated_at"}
    assert (await t.client.get(f"{A}/{body['id']}")).json() == body
    assert (await t.post(A, {"name": "Inventory Scout", "agent_type": "delegated"})).status_code == 409  # duplicate name
    for bad in (
        {"name": "x", "agent_type": "human"}, {"name": "", "agent_type": "independent"},
        {"name": "x" * 101, "agent_type": "independent"}, {"name": "x", "agent_type": "independent", "description": "d" * 501},
        {"name": "x", "agent_type": "independent", "status": "revoked"},          # cannot choose a status
        {"name": "x", "agent_type": "independent", "organization_id": str(uuid.uuid4())},  # cannot choose an organization
        {"agent_type": "independent"}, {},
    ):
        r = await t.post(A, bad)
        assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error", bad
        assert "organization_id" not in r.text


async def test_delegated_type_is_recorded(make_tenant):
    t = await make_tenant()
    assert (await register_agent(t, "delegated"))["agent_type"] == "delegated"


@pytest.mark.parametrize(
    "start,action,expected",
    [
        ("active", "suspend", 200), ("active", "reactivate", 409), ("active", "revoke", 200),
        ("suspended", "suspend", 409), ("suspended", "reactivate", 200), ("suspended", "revoke", 200),
        ("revoked", "suspend", 409), ("revoked", "reactivate", 409), ("revoked", "revoke", 409),
    ],
)
async def test_lifecycle_transition_table(make_tenant, start, action, expected):
    t = await make_tenant()
    agent = await register_agent(t)
    if start in ("suspended", "revoked"):
        assert (await t.post(f"{A}/{agent['id']}/{'suspend' if start == 'suspended' else 'revoke'}")).status_code == 200
    r = await t.post(f"{A}/{agent['id']}/{action}")
    assert r.status_code == expected
    if expected == 409:
        assert r.json()["error"]["code"] == "invalid_transition"
        assert (await t.client.get(f"{A}/{agent['id']}")).json()["status"] == start


async def test_revocation_is_terminal_and_revokes_credentials(make_tenant):
    t = await make_tenant()
    agent = await register_agent(t)
    await issue_credential(t, agent["id"])
    await issue_credential(t, agent["id"])
    assert (await t.post(f"{A}/{agent['id']}/revoke")).json()["status"] == "revoked"
    creds = (await t.client.get(f"{A}/{agent['id']}/credentials")).json()
    assert [c["status"] for c in creds] == ["revoked", "revoked"]
    for action in ("reactivate", "suspend", "revoke"):
        assert (await t.post(f"{A}/{agent['id']}/{action}")).status_code == 409
    assert (await t.post(f"{A}/{agent['id']}/credentials", {})).status_code == 409


async def test_organization_isolation(make_tenant):
    a, b = await make_tenant(), await make_tenant()
    mine = await register_agent(a, name="shared-name")
    await register_agent(b, name="shared-name")  # same name in another organization is fine
    cred = await issue_credential(a, mine["id"])
    paths = [
        ("GET", f"{A}/{mine['id']}"), ("POST", f"{A}/{mine['id']}/suspend"), ("POST", f"{A}/{mine['id']}/revoke"),
        ("POST", f"{A}/{mine['id']}/reactivate"), ("POST", f"{A}/{mine['id']}/credentials"),
        ("GET", f"{A}/{mine['id']}/credentials"),
        ("POST", f"{A}/{mine['id']}/credentials/{cred['id']}/revoke"),
    ]
    for method, path in paths:
        r = await (b.client.get(path) if method == "GET" else b.post(path, {}))
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", (method, path)
    listed = (await b.client.get(A)).json()
    assert [x["name"] for x in listed] == ["shared-name"] and listed[0]["id"] != mine["id"]
    # nothing about the owner's agent or credential changed
    assert (await a.client.get(f"{A}/{mine['id']}")).json()["status"] == "active"
    assert (await a.client.get(f"{A}/{mine['id']}/credentials")).json()[0]["status"] == "active"


async def test_pagination_is_bounded(make_tenant):
    t = await make_tenant()
    for _ in range(3):
        await register_agent(t)
    assert len((await t.client.get(A, params={"limit": 2})).json()) == 2
    assert len((await t.client.get(A, params={"limit": 2, "offset": 2})).json()) == 1
    for bad in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
        assert (await t.client.get(A, params=bad)).status_code == 422


async def test_every_mutation_is_audited_with_the_actor(make_tenant, engine):
    t = await make_tenant()
    agent = await register_agent(t)
    cred = await issue_credential(t, agent["id"])
    await t.post(f"{A}/{agent['id']}/credentials/{cred['id']}/revoke")
    await t.post(f"{A}/{agent['id']}/suspend")
    await t.post(f"{A}/{agent['id']}/reactivate")
    await t.post(f"{A}/{agent['id']}/revoke")
    async with engine.connect() as c:
        rows = (await c.execute(text(
            "select event_type, actor_type, actor_id, target_type, target_id, request_id is not null, metadata::text "
            "from audit_events where organization_id = :o and event_type not like 'auth.%' order by created_at"),
            {"o": t.org_id})).all()
    assert [r[0] for r in rows] == ["agent.registered", "credential.issued", "credential.revoked",
                                    "agent.suspended", "agent.reactivated", "agent.revoked"]
    assert all(r[1] == "admin" and r[2] == t.admin_id and r[5] for r in rows)
    flat = repr(rows)
    assert cred["token"] not in flat


async def test_audit_failure_rolls_the_mutation_back(make_tenant, engine, monkeypatch):
    t = await make_tenant()

    async def broken(*args, **kwargs):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr(audit, "record", broken)
    r = await t.post(A, {"name": "ghost", "agent_type": "independent"})
    assert r.status_code == 500 and "audit store" not in r.text
    monkeypatch.undo()
    assert (await t.client.get(A)).json() == []  # the agent insert did not survive
    async with engine.connect() as c:
        assert (await c.execute(text("select count(*) from agents where name = 'ghost'"))).scalar_one() == 0
