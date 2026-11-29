import hashlib
import re
from datetime import datetime

import pytest
from sqlalchemy import text

from tests.integration.conftest import issue_credential, register_agent

pytestmark = pytest.mark.integration
A = "/api/v1/agents"
SAFE_KEYS = {"id", "agent_id", "label", "created_at", "expires_at", "revoked_at", "status", "purpose"}


def ttl_seconds(cred) -> int:
    return round((datetime.fromisoformat(cred["expires_at"]) - datetime.fromisoformat(cred["created_at"])).total_seconds())


async def test_issue_returns_the_plaintext_once_and_stores_only_the_hash(make_tenant, engine):
    t = await make_tenant()
    agent = await register_agent(t)
    r = await t.post(f"{A}/{agent['id']}/credentials", {"label": "ci"})
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
    cred = r.json()
    token = cred["token"]
    assert re.fullmatch(r"wda_[A-Za-z0-9_-]{43}", token)  # 256 bits, distinct prefix
    assert set(cred) == SAFE_KEYS | {"token"} and cred["status"] == "active" and cred["label"] == "ci"
    async with engine.connect() as c:
        stored = (await c.execute(text("select token_hash from credentials where id = :i"), {"i": cred["id"]})).scalar_one()
        leaked = (await c.execute(text("select count(*) from credentials where token_hash = :t or label = :t"), {"t": token})).scalar_one()
    assert stored == hashlib.sha256(token.encode()).hexdigest() and leaked == 0
    # never shown again, in any later response
    listing = await t.client.get(f"{A}/{agent['id']}/credentials")
    assert token not in listing.text and stored not in listing.text
    assert all(set(item) == SAFE_KEYS for item in listing.json())
    assert token not in (await t.client.get(f"{A}/{agent['id']}")).text


async def test_lifetime_default_custom_and_bounds(make_tenant):
    t = await make_tenant()
    agent = await register_agent(t)
    assert ttl_seconds(await issue_credential(t, agent["id"])) == 24 * 3600
    assert ttl_seconds(await issue_credential(t, agent["id"], ttl_seconds=3600)) == 3600
    assert ttl_seconds(await issue_credential(t, agent["id"], ttl_seconds=60)) == 60
    assert ttl_seconds(await issue_credential(t, agent["id"], ttl_seconds=604800)) == 604800  # the maximum
    for bad in (59, 0, -1, 604801, 10**9, "3600", 3600.5, True):
        r = await t.post(f"{A}/{agent['id']}/credentials", {"ttl_seconds": bad})
        assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error", bad
    for bad_body in ({"label": ""}, {"label": "x" * 65}, {"extra": 1}, {"agent_id": "x"}):
        assert (await t.post(f"{A}/{agent['id']}/credentials", bad_body)).status_code == 422


async def test_multiple_credentials_are_independent(make_tenant):
    t = await make_tenant()
    agent = await register_agent(t)
    first, second, third = [await issue_credential(t, agent["id"]) for _ in range(3)]
    assert len({first["token"], second["token"], third["token"]}) == 3
    r = await t.post(f"{A}/{agent['id']}/credentials/{second['id']}/revoke")
    assert r.status_code == 200 and r.json()["status"] == "revoked" and r.json()["revoked_at"]
    assert "token" not in r.json()
    statuses = {c["id"]: c["status"] for c in (await t.client.get(f"{A}/{agent['id']}/credentials")).json()}
    assert statuses == {first["id"]: "active", second["id"]: "revoked", third["id"]: "active"}
    again = await t.post(f"{A}/{agent['id']}/credentials/{second['id']}/revoke")
    assert again.status_code == 409 and again.json()["error"]["code"] == "invalid_transition"


async def test_expired_credentials_are_reported_expired(make_tenant, engine):
    t = await make_tenant()
    agent = await register_agent(t)
    cred = await issue_credential(t, agent["id"])
    async with engine.begin() as c:
        await c.execute(text("update credentials set created_at = now() - interval '2 hours', "
                             "expires_at = now() - interval '1 hour' where id = :i"), {"i": cred["id"]})
    assert (await t.client.get(f"{A}/{agent['id']}/credentials")).json()[0]["status"] == "expired"


@pytest.mark.parametrize("action", ["suspend", "revoke"])
async def test_credentials_cannot_be_issued_for_inactive_agents(make_tenant, action):
    t = await make_tenant()
    agent = await register_agent(t)
    await t.post(f"{A}/{agent['id']}/{action}")
    r = await t.post(f"{A}/{agent['id']}/credentials", {})
    assert r.status_code == 409 and r.json()["error"]["code"] == "agent_not_active"
    assert (await t.client.get(f"{A}/{agent['id']}/credentials")).json() == []


async def test_unknown_credential_and_agent_mismatch_are_404(make_tenant):
    t = await make_tenant()
    a1, a2 = await register_agent(t), await register_agent(t)
    cred = await issue_credential(t, a1["id"])
    wrong_agent = await t.post(f"{A}/{a2['id']}/credentials/{cred['id']}/revoke")
    assert wrong_agent.status_code == 404
    assert (await t.client.get(f"{A}/{a1['id']}/credentials")).json()[0]["status"] == "active"
