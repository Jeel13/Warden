import dataclasses
import uuid

import pytest
from sqlalchemy import text

from app.core.database import create_session_factory
from app.policies.context import BoundaryKind
from app.policies.domain import DecisionKind
from app.policies.evaluator import evaluate
from app.policies.service import load_policies
from app.organizations.seed import seed_demo_organization
from tests.integration.conftest import run_command
from tests.unit.policy_helpers import context

pytestmark = pytest.mark.integration
EXPECTED_POLICIES = {
    "inventory-scout-read", "shopping-assistant-catalog", "shopping-assistant-orders-read",
    "shopping-assistant-refund", "shopping-assistant-delete-deny",
}


async def reset_and_seed(engine):
    async with engine.begin() as c:
        await c.execute(text("truncate organizations cascade"))
    result = run_command("app.cli", "seed")
    assert result.returncode == 0, result.stdout + result.stderr
    return result


async def rows(engine, sql, **p):
    async with engine.connect() as c:
        return (await c.execute(text(sql), p)).all()


async def test_seed_creates_the_demo_agents_and_policies_once(engine, migrated_database):
    first = await reset_and_seed(engine)
    assert "demo agents and policies: 7 created, 0 unchanged, 0 drifted" in first.stdout
    agents = {r.name: r for r in await rows(engine, "select id, name, agent_type, status from agents")}
    assert {n: (a.agent_type, a.status) for n, a in agents.items()} == {
        "Inventory Scout": ("independent", "active"), "Shopping Assistant": ("delegated", "active")}
    policies = await rows(engine, "select id, name, version, enabled, created_by, target, rules from policies")
    assert {p.name for p in policies} == EXPECTED_POLICIES
    assert all(p.version == 1 and p.enabled and p.created_by is None for p in policies)
    for p in policies:  # explicit agent IDs and operations only, no wildcards
        want = agents["Inventory Scout" if p.name.startswith("inventory") else "Shopping Assistant"].id
        assert p.target["agent_ids"] == [str(want)] and p.target["operation_ids"]

    second = run_command("app.cli", "seed")
    assert second.returncode == 0 and "demo agents and policies: 0 created, 7 unchanged, 0 drifted" in second.stdout
    after = await rows(engine, "select id, version from policies")
    assert {(p.id, p.version) for p in policies} == {(r.id, r.version) for r in after}
    assert (await rows(engine, "select count(*) from agents"))[0][0] == 2


async def test_seed_issues_no_credentials_delegations_tasks_or_customers(engine, migrated_database):
    await reset_and_seed(engine)
    assert (await rows(engine, "select count(*) from credentials"))[0][0] == 0
    tables = {r[0] for r in await rows(engine, "select tablename from pg_tables where schemaname = 'public'")}
    assert not tables & {"tasks", "customers"}
    for table in ("delegations", "task_grants", "external_users", "consent_sessions", "budget_reservations", "approvals"):
        assert (await rows(engine, f"select count(*) from {table}"))[0][0] == 0, table  # no fake delegations or tasks
    events = await rows(engine, "select event_type, actor_type, details::text from audit_events where event_type like 'credential.%'")
    assert events == []
    audited = await rows(engine, "select event_type, actor_type from audit_events where event_type in ('policy.created', 'agent.registered')")
    assert sorted(audited) == sorted([("agent.registered", "system")] * 2 + [("policy.created", "system")] * 5)


async def test_drift_is_reported_and_nothing_is_overwritten(engine, migrated_database):
    await reset_and_seed(engine)
    async with engine.begin() as c:
        await c.execute(text("update policies set rules = cast(:r as jsonb), version = 4 where name = 'shopping-assistant-refund'"),
                        {"r": '[{"id": "owned-order", "effect": "allow", "conditions": []}]'})
        await c.execute(text("update agents set status = 'revoked' where name = 'Inventory Scout'"))
        await c.execute(text("update policies set description = 'edited' where name = 'inventory-scout-read'"))
    result = run_command("app.cli", "seed")
    assert result.returncode == 3
    assert "DRIFT (left unchanged): policy shopping-assistant-refund" in result.stdout
    assert "DRIFT (left unchanged): policy inventory-scout-read" in result.stdout
    assert "DRIFT (left unchanged): agent Inventory Scout" in result.stdout
    assert "demo agents and policies: 0 created, 4 unchanged, 3 drifted" in result.stdout
    refund = (await rows(engine, "select version, rules from policies where name = 'shopping-assistant-refund'"))[0]
    assert refund.version == 4 and refund.rules == [{"id": "owned-order", "effect": "allow", "conditions": []}]
    assert (await rows(engine, "select status from agents where name = 'Inventory Scout'"))[0][0] == "revoked"
    assert (await rows(engine, "select description from policies where name = 'inventory-scout-read'"))[0][0] == "edited"


async def test_an_administrator_disabling_a_policy_is_not_drift(engine, migrated_database):
    await reset_and_seed(engine)
    async with engine.begin() as c:
        await c.execute(text("update policies set enabled = false where name = 'shopping-assistant-delete-deny'"))
    result = run_command("app.cli", "seed")
    assert result.returncode == 0 and "0 drifted" in result.stdout
    assert (await rows(engine, "select enabled from policies where name = 'shopping-assistant-delete-deny'"))[0][0] is False


async def test_missing_registry_is_reported_not_papered_over(engine, migrated_database):
    from app.policies.demo_seed import seed_demo_policies
    async with engine.begin() as c:
        await c.execute(text("truncate organizations cascade"))
    async with create_session_factory(engine)() as s:
        await seed_demo_organization(s)
        org = (await s.execute(text("select id from organizations"))).scalar_one()
        report = await seed_demo_policies(s, org, default_ttl_seconds=3600, max_ttl_seconds=7200)
        await s.rollback()
    assert report.created == [] and report.drift and "registry" in report.drift[0]


async def test_seeded_policies_produce_the_documented_decisions(engine, migrated_database):
    await reset_and_seed(engine)
    org = (await rows(engine, "select id from organizations"))[0][0]
    svc = (await rows(engine, "select id from services where slug = 'merchanthub'"))[0][0]
    agents = {r.name: str(r.id) for r in await rows(engine, "select id, name from agents")}
    scout, assistant = agents["Inventory Scout"], agents["Shopping Assistant"]

    async def decide(agent_id, op, method, *, delegated, owner="cust-1", body=None, resource=True):
        async with create_session_factory(engine)() as s:
            policies = await load_policies(s, org, svc, uuid.UUID(agent_id))
        ctx = context(agent_type="delegated" if delegated else "independent", op=op, method=method, agent=agent_id, org=str(org),
                      svc=str(svc), user="cust-1" if delegated else None, owner=owner, body=body, resource=resource)
        return evaluate(policies, ctx)

    ok = lambda d: (d.kind, d.reason_code)  # noqa: E731
    # Inventory Scout: reads allowed, everything else denied by default
    for op in ("products.read", "inventory.read"):
        assert ok(await decide(scout, op, "GET", delegated=False, resource=False)) == (DecisionKind.ALLOW, "allowed")
    for op, method in (("orders.read", "GET"), ("orders.refund", "POST"), ("orders.delete", "DELETE"), ("reports.read", "GET")):
        assert ok(await decide(scout, op, method, delegated=False, body={"amount_cents": 1} if op == "orders.refund" else None)).__getitem__(0) is DecisionKind.DENY

    # Shopping Assistant
    assert ok(await decide(assistant, "products.read", "GET", delegated=True, resource=False)) == (DecisionKind.ALLOW, "allowed")
    for op in ("orders.read", "orders.tracking"):
        assert ok(await decide(assistant, op, "GET", delegated=True)) == (DecisionKind.ALLOW, "allowed")
        assert ok(await decide(assistant, op, "GET", delegated=True, owner="cust-2")) == (DecisionKind.DENY, "no_matching_allow")
    refund = lambda amount, **kw: decide(assistant, "orders.refund", "POST", delegated=True, body={"amount_cents": amount, "currency": "USD"}, **kw)  # noqa: E731
    assert ok(await refund(2500)) == (DecisionKind.ALLOW, "allowed")
    assert ok(await refund(5000)) == (DecisionKind.ALLOW, "allowed")
    assert ok(await refund(7500)) == (DecisionKind.REVIEW, "review_required")
    assert ok(await refund(7500, owner="cust-2")) == (DecisionKind.DENY, "no_matching_allow")
    assert ok(await decide(assistant, "orders.delete", "DELETE", delegated=True)) == (DecisionKind.DENY, "explicit_deny")
    assert ok(await decide(assistant, "inventory.read", "GET", delegated=True, resource=False)) == (DecisionKind.DENY, "no_applicable_policy")
    assert ok(await decide(assistant, "reports.read", "GET", delegated=True, resource=False)) == (DecisionKind.DENY, "no_applicable_policy")
