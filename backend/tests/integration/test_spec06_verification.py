"""Pre-Specification 07 verification of Specification 06 behavior (regression tests)."""

import asyncio
import time
import uuid

import pytest
from sqlalchemy import text

from app.core.database import create_session_factory
from app.gateway import recorder as recorder_module
from app.identity.authenticator import AgentPrincipal
from app.identity.enums import AgentType
from app.identity.tokens import hash_token
from tests.integration.delegation_support import (
    approve, bootstrap_token, create_task, customer_login, request_delegation,
)
from tests.integration.gateway_support import bearer
from tests.integration.test_delegated_gateway import (  # noqa: F401  (fixtures)
    G, app, counters, env, hub_refunds, key, refund, reservations, transport,
)

pytestmark = pytest.mark.integration
R = "/api/v1/agent/delegation-requests"


async def approved(app, client, boot, hub):
    consent_id = (await request_delegation(client, boot)).json()["id"]
    _, cust = await customer_login(app, consent_id, "customer_001", hub.passwords["customer_001"])
    assert (await approve(cust, consent_id)).status_code == 200
    return consent_id


# 1. Concurrent polling never leaves more than one valid code.
async def test_concurrent_polling_leaves_exactly_one_valid_code(app, env, hub, engine):
    tenant, world, client, _, _ = env
    boot = await bootstrap_token(tenant, world.agents["assistant"]["id"])
    consent_id = await approved(app, client, boot, hub)
    polls = await asyncio.gather(*[client.get(f"{R}/{consent_id}", headers=bearer(boot)) for _ in range(8)])
    codes = [p.json()["authorization_code"] for p in polls]
    assert len(set(codes)) == 8
    async with engine.connect() as c:
        stored = (await c.execute(text("select code_hash from consent_sessions where id = cast(:i as uuid)"), {"i": consent_id})).scalar_one()
    valid = [c for c in codes if hash_token(c) == stored]
    assert len(valid) == 1  # every other minted code was replaced under the row lock
    for stale in (c for c in codes if c != valid[0]):
        assert (await client.post(f"{R}/{consent_id}/exchange", json={"code": stale}, headers=bearer(boot))).status_code == 400
    assert (await client.post(f"{R}/{consent_id}/exchange", json={"code": valid[0]}, headers=bearer(boot))).status_code == 201


# 2. Code delivery stays bound to the initiating, currently valid bootstrap credential.
async def test_code_delivery_requires_the_initiating_credential_to_stay_valid(app, env, hub):
    tenant, world, client, _, _ = env
    agent_id = world.agents["assistant"]["id"]
    boot_cred = (await tenant.post(f"/api/v1/agents/{agent_id}/credentials", {})).json()
    consent_id = await approved(app, client, boot_cred["token"], hub)
    await tenant.post(f"/api/v1/agents/{agent_id}/credentials/{boot_cred['id']}/revoke")
    r = await client.get(f"{R}/{consent_id}", headers=bearer(boot_cred["token"]))
    assert r.status_code == 401 and "authorization_code" not in r.text
    other = await bootstrap_token(tenant, agent_id)
    assert (await client.get(f"{R}/{consent_id}", headers=bearer(other))).status_code == 404


# 3. A retried logical refund under a different task is not executed again.
async def test_the_same_idempotency_key_under_a_new_task_does_not_repeat_the_refund(env, transport, hub, engine):
    _, _, client, _, d = env
    k = key()
    first_task = (await create_task(client, d["token"])).json()
    assert (await refund(client, first_task["token"], 2500, headers=k)).status_code == 201
    second_task = (await create_task(client, d["token"])).json()
    retry = await refund(client, second_task["token"], 2500, headers=k)
    assert retry.status_code == 409 and retry.json()["error"]["code"] == "duplicate_request"
    different = await refund(client, second_task["token"], 2600, headers=k)
    assert different.status_code == 409 and different.json()["error"]["code"] == "idempotency_key_conflict"
    assert await hub_refunds(hub) == (2500, 1)
    fresh = await refund(client, second_task["token"], 2500)  # a new logical operation uses a new key
    assert fresh.status_code == 201 and await hub_refunds(hub) == (5000, 2)
    keys = [h["idempotency-key"] for m, p, h in transport.business("POST")]
    assert len(set(keys)) == 2  # the upstream key is stable per logical operation, not per task


# 4. The reservation transaction re-checks authority that changed after the eligibility check.
@pytest.mark.parametrize("change", ["credential", "task", "delegation", "agent"])
async def test_the_reservation_transaction_revalidates_current_authority(env, transport, hub, engine, monkeypatch, change):
    tenant, world, client, _, d = env
    task = (await create_task(client, d["token"])).json()
    original = recorder_module.RequestRecorder.decision_with_reservation

    async def change_then_reserve(self, decision, reservation):
        async with engine.begin() as c:
            if change == "credential":
                await c.execute(text("update credentials set revoked_at = now() where id = :i"), {"i": self._principal.credential_id})
            elif change == "task":
                await c.execute(text("update task_grants set status = 'revoked', revoked_at = now() where id = cast(:i as uuid)"), {"i": task["id"]})
            elif change == "delegation":
                await c.execute(text("update delegations set status = 'revoked', revoked_at = now() where id = cast(:i as uuid)"), {"i": d["delegation_id"]})
            else:
                await c.execute(text("update agents set status = 'suspended' where id = :i"), {"i": self._principal.agent_id})
        return await original(self, decision, reservation)

    monkeypatch.setattr(recorder_module.RequestRecorder, "decision_with_reservation", change_then_reserve)
    r = await refund(client, task["token"], 2500)
    assert r.status_code == 403 and r.json()["error"]["reason_code"] == "authority_changed"
    assert transport.business("POST") == [] and await reservations(engine, d["delegation_id"]) == []
    assert await counters(engine, d["delegation_id"], task["id"]) == (0, (0, 0))


# 5. A reservation is released at most once, even under concurrent settlement.
async def test_a_reservation_cannot_be_released_twice(env, hub, engine, monkeypatch):
    tenant, world, client, _, d = env
    task = (await create_task(client, d["token"], max_budget_operations=2)).json()
    assert (await refund(client, task["token"], 1000)).status_code == 201  # counters above the amount, so a double release would not hit the >= 0 check

    async def broken(self, *a, **k):
        raise recorder_module.PersistenceFailure("outcome")

    monkeypatch.setattr(recorder_module.RequestRecorder, "outcome", broken)
    r = await refund(client, task["token"], 2500)
    monkeypatch.undo()
    assert await reservations(engine, d["delegation_id"]) == [(1000, "consumed"), (2500, "reserved")]
    async with engine.connect() as c:
        res = (await c.execute(text("select id, api_request_id from budget_reservations where delegation_id = cast(:i as uuid) and status = 'reserved'"),
                               {"i": d["delegation_id"]})).one()
        cred = (await c.execute(text("select credential_id from api_requests where id = :i"), {"i": res.api_request_id})).scalar_one()
    principal = AgentPrincipal(tenant.org_id, uuid.UUID(world.agents["assistant"]["id"]), cred, AgentType.DELEGATED, "task",
                               uuid.UUID(d["delegation_id"]), uuid.UUID(task["id"]))

    def settler():
        rec = recorder_module.RequestRecorder(create_session_factory(engine), res.api_request_id, principal, "POST", time.perf_counter())
        rec.reservation_id = res.id
        return rec.outcome("failed_pre_dispatch", reason="test", settlement="release")

    await asyncio.gather(*[settler() for _ in range(5)], return_exceptions=True)
    assert await reservations(engine, d["delegation_id"]) == [(1000, "consumed"), (2500, "released")]
    assert await counters(engine, d["delegation_id"], task["id"]) == (1000, (1000, 1))  # released exactly once


# ------------------------------------------------------------------ Specification 09: upgrade compatibility
async def test_a_reservation_made_before_the_scope_change_still_blocks_a_retry(env, transport, hub, engine):
    """Reservations from before Specification 07 carry the task-inclusive scope. A retry with the same key under
    the same task must still be a duplicate (409), with no second reservation and no second refund."""
    import hashlib
    _, world, client, _, d = env
    task = (await create_task(client, d["token"], max_budget_operations=2)).json()
    headers = {"Idempotency-Key": "k-legacy-" + uuid.uuid4().hex}
    first = await refund(client, task["token"], 2500, headers=headers)
    assert first.status_code == 201
    legacy_raw = (f"{world.tenant.org_id}:{world.agents['assistant']['id']}:{d['delegation_id']}:{task['id']}:"
                  f"orders.refund:{headers['Idempotency-Key']}")
    async with engine.begin() as c:  # rewrite the stored scope as the Specification 06 code computed it
        await c.execute(text("update budget_reservations set idempotency_scope = :s where api_request_id = cast(:r as uuid)"),
                        {"s": hashlib.sha256(legacy_raw.encode()).hexdigest(), "r": first.headers["x-request-id"]})
    again = await refund(client, task["token"], 2500, headers=headers)
    assert again.status_code == 409 and again.json()["error"]["code"] == "duplicate_request"
    changed = await refund(client, task["token"], 2400, headers=headers)
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "idempotency_key_conflict"
    assert await hub_refunds(hub) == (2500, 1) and len(await reservations(engine, d["delegation_id"])) == 1


async def test_a_pre_upgrade_reservation_blocks_a_retry_through_another_task(env, transport, hub, engine):
    """The cross-task case: the reservation was made before Specification 07 under task A (task-inclusive scope).
    A retry with the same key through a different task B must be a duplicate, never a second refund."""
    import hashlib
    _, world, client, _, d = env
    task_a = (await create_task(client, d["token"], max_budget_operations=2)).json()
    headers = {"Idempotency-Key": "k-legacy-x-" + uuid.uuid4().hex}
    first = await refund(client, task_a["token"], 2500, headers=headers)
    assert first.status_code == 201
    legacy_raw = (f"{world.tenant.org_id}:{world.agents['assistant']['id']}:{d['delegation_id']}:{task_a['id']}:"
                  f"orders.refund:{headers['Idempotency-Key']}")
    async with engine.begin() as c:
        await c.execute(text("update budget_reservations set idempotency_scope = :s where api_request_id = cast(:r as uuid)"),
                        {"s": hashlib.sha256(legacy_raw.encode()).hexdigest(), "r": first.headers["x-request-id"]})
    task_b = (await create_task(client, d["token"], max_budget_operations=2)).json()
    again = await refund(client, task_b["token"], 2500, headers=headers)
    assert again.status_code == 409 and again.json()["error"]["code"] == "duplicate_request"
    changed = await refund(client, task_b["token"], 2400, headers=headers)
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "idempotency_key_conflict"
    assert await hub_refunds(hub) == (2500, 1) and len(await reservations(engine, d["delegation_id"])) == 1
    fresh = await refund(client, task_b["token"], 2500)  # a new logical operation (new key) is still allowed
    assert fresh.status_code == 201 and await hub_refunds(hub) == (5000, 2)
