"""Policies written through the API, loaded from PostgreSQL and evaluated by the pure engine."""

import uuid

import pytest
from sqlalchemy import text

from app.core.database import create_session_factory
from app.policies.context import BoundaryKind, DelegationContext, HardBoundary
from app.policies.domain import DecisionKind
from app.policies.evaluator import evaluate
from app.policies.service import StoredPolicyInvalid, load_policies
from tests.integration.conftest import build_world, policy_body
from tests.unit.policy_helpers import context

pytestmark = pytest.mark.integration
P = "/api/v1/policies"
OWNED = {"field": "resource.owner_id", "op": "eq", "value_from": "principal.delegated_user_id"}


async def setup_policies(world):
    t, a = world.tenant, world.assistant
    made = {}
    specs = {
        "scout": dict(agent=world.scout, ops=("products.read",), rules=[{"id": "open", "effect": "allow", "conditions": []}]),
        "catalog": dict(agent=a, ops=("products.read",), rules=[{"id": "open", "effect": "allow", "conditions": []}]),
        "reads": dict(agent=a, ops=("orders.read",), rules=[{"id": "owned", "effect": "allow", "conditions": [OWNED]}]),
        "refund": dict(agent=a, ops=("orders.refund",), rules=[
            {"id": "owned", "effect": "allow", "conditions": [OWNED]},
            {"id": "large", "effect": "review", "conditions": [{"field": "request.body.amount_cents", "op": "gt", "value": 5000}]}]),
        "delete": dict(agent=a, ops=("orders.delete",), rules=[{"id": "stop", "effect": "deny", "conditions": []}]),
    }
    for key, spec in specs.items():
        body = policy_body(world, name=key, **{k: v for k, v in spec.items() if k not in ("agent", "ops", "rules")},
                           agent=spec["agent"], ops=spec["ops"], rules=spec["rules"])
        body["target"]["agent_type"] = "delegated" if spec["agent"] is a else "independent"
        r = await t.post(P, body)
        assert r.status_code == 201, r.text
        made[key] = r.json()
    return made


def ctx_for(world, *, agent, op, method, owner="cust-1", user="cust-1", body=None, delegated=True, **kw):
    return context(
        agent_type="delegated" if delegated else "independent", op=op, method=method, agent=agent["id"],
        org=str(world.tenant.org_id), svc=world.service_id, user=user, owner=owner, body=body, **kw)


async def decide(engine, world, agent, **kw):
    async with create_session_factory(engine)() as s:
        policies = await load_policies(s, world.tenant.org_id, uuid.UUID(world.service_id), uuid.UUID(agent["id"]))
    return evaluate(policies, ctx_for(world, agent=agent, **kw)), policies


async def test_demonstration_scenarios_from_stored_policies(world, engine):
    await setup_policies(world)
    a, s = world.assistant, world.scout
    kinds = lambda d: (d.kind, d.reason_code)  # noqa: E731

    d, loaded = await decide(engine, world, a, op="products.read", method="GET", resource=False)
    assert kinds(d) == (DecisionKind.ALLOW, "allowed") and len(loaded) == 4  # the scout's policy is not loaded for the assistant

    assert kinds((await decide(engine, world, a, op="orders.read", method="GET"))[0]) == (DecisionKind.ALLOW, "allowed")
    assert kinds((await decide(engine, world, a, op="orders.read", method="GET", owner="cust-2"))[0]) == (DecisionKind.DENY, "no_matching_allow")

    refund = dict(op="orders.refund", method="POST")
    assert kinds((await decide(engine, world, a, **refund, body={"amount_cents": 2500, "currency": "USD"}))[0]) == (DecisionKind.ALLOW, "allowed")
    assert kinds((await decide(engine, world, a, **refund, body={"amount_cents": 5000, "currency": "USD"}))[0]) == (DecisionKind.ALLOW, "allowed")
    d = (await decide(engine, world, a, **refund, body={"amount_cents": 5001, "currency": "USD"}))[0]
    assert kinds(d) == (DecisionKind.REVIEW, "review_required") and [m.rule_id for m in d.review_requirements] == ["large"]
    d = (await decide(engine, world, a, **refund, owner="cust-2", body={"amount_cents": 7500, "currency": "USD"}))[0]
    assert kinds(d) == (DecisionKind.DENY, "no_matching_allow")  # a review rule cannot authorize someone else's order

    assert kinds((await decide(engine, world, a, op="orders.delete", method="DELETE"))[0]) == (DecisionKind.DENY, "explicit_deny")
    assert kinds((await decide(engine, world, a, op="inventory.read", method="GET", resource=False))[0]) == (DecisionKind.DENY, "no_applicable_policy")

    assert kinds((await decide(engine, world, s, op="products.read", method="GET", delegated=False, user=None, resource=False))[0]) == (DecisionKind.ALLOW, "allowed")
    assert kinds((await decide(engine, world, s, op="orders.refund", method="POST", delegated=False, user=None,
                               body={"amount_cents": 1, "currency": "USD"}))[0]) == (DecisionKind.DENY, "no_applicable_policy")


async def test_hard_boundaries_still_apply_to_stored_allow_policies(world, engine):
    await setup_policies(world)
    a = world.assistant
    async with create_session_factory(engine)() as s:
        policies = await load_policies(s, world.tenant.org_id, uuid.UUID(world.service_id), uuid.UUID(a["id"]))
    ok = ctx_for(world, agent=a, op="products.read", method="GET", resource=False)
    assert evaluate(policies, ok).kind is DecisionKind.ALLOW
    import dataclasses
    no_delegation = dataclasses.replace(ok, delegation=DelegationContext(ok.delegation.applicability, False, "cust-1", True))
    assert evaluate(policies, no_delegation).reason_code == "delegation_required"
    no_entitlement = dataclasses.replace(ok, boundaries=tuple(b for b in ok.boundaries if b.kind is not BoundaryKind.CUSTOMER_ENTITLEMENT))
    assert evaluate(policies, no_entitlement).reason_code == "boundary_missing"
    unsatisfied = dataclasses.replace(ok, boundaries=tuple(HardBoundary(b.kind, False) if b.kind is BoundaryKind.CUSTOMER_ENTITLEMENT else b for b in ok.boundaries))
    assert evaluate(policies, unsatisfied).reason_code == "boundary_customer_entitlement"


async def test_disabling_a_policy_removes_its_grant_on_the_next_load(world, engine):
    made = await setup_policies(world)
    refund = dict(op="orders.refund", method="POST", body={"amount_cents": 100, "currency": "USD"})
    assert (await decide(engine, world, world.assistant, **refund))[0].kind is DecisionKind.ALLOW
    r = await world.tenant.post(f"{P}/{made['refund']['id']}/disable", {"expected_version": 1})
    assert r.status_code == 200
    d, loaded = await decide(engine, world, world.assistant, **refund)
    assert d.reason_code == "no_applicable_policy" and made["refund"]["id"] not in {p.id for p in loaded}
    await world.tenant.post(f"{P}/{made['refund']['id']}/enable", {"expected_version": 2})
    assert (await decide(engine, world, world.assistant, **refund))[0].kind is DecisionKind.ALLOW


async def test_updated_rules_take_effect_with_their_new_version(world, engine):
    made = await setup_policies(world)
    stricter = [{"id": "owned", "effect": "allow", "conditions": [OWNED]},
                {"id": "large", "effect": "review", "conditions": [{"field": "request.body.amount_cents", "op": "gt", "value": 1000}]}]
    assert (await world.tenant.patch(f"{P}/{made['refund']['id']}", {"expected_version": 1, "rules": stricter})).status_code == 200
    d, _ = await decide(engine, world, world.assistant, op="orders.refund", method="POST", body={"amount_cents": 2500, "currency": "USD"})
    assert d.kind is DecisionKind.REVIEW
    assert {(m.policy_id, m.policy_version) for m in d.matched} == {(made["refund"]["id"], 2)}


async def test_loader_is_organization_scoped(world, engine, make_tenant, settings):
    await setup_policies(world)
    other = await build_world(await make_tenant(), settings)
    async with create_session_factory(engine)() as s:
        assert await load_policies(s, other.tenant.org_id, uuid.UUID(other.service_id), uuid.UUID(world.assistant["id"])) == []
        assert await load_policies(s, other.tenant.org_id, uuid.UUID(world.service_id), uuid.UUID(world.assistant["id"])) == []
        assert len(await load_policies(s, world.tenant.org_id, uuid.UUID(world.service_id), uuid.UUID(world.assistant["id"]))) == 4


async def test_a_corrupt_stored_policy_fails_closed_instead_of_being_skipped(world, engine):
    made = await setup_policies(world)
    async with engine.begin() as c:
        await c.execute(text("update policies set rules = cast(:r as jsonb) where id = :i"),
                        {"r": '[{"id": "x", "effect": "allow", "conditions": [{"field": "principal.password", "op": "eq", "value": "x"}]}]',
                         "i": uuid.UUID(made["delete"]["id"])})
    async with create_session_factory(engine)() as s:
        with pytest.raises(StoredPolicyInvalid):
            await load_policies(s, world.tenant.org_id, uuid.UUID(world.service_id), uuid.UUID(world.assistant["id"]))
