import asyncio
import json
import uuid

import pytest
from sqlalchemy import text

from app.audit.service import audit
from tests.integration.conftest import ORIGIN, build_world, policy_body, register_agent

pytestmark = pytest.mark.integration
P = "/api/v1/policies"
SOME = str(uuid.uuid4())
ALLOW_ALL = [{"id": "open", "effect": "allow", "conditions": []}]
ROUTES = [("POST", P), ("GET", P), ("GET", f"{P}/{SOME}"), ("PATCH", f"{P}/{SOME}"),
          ("POST", f"{P}/{SOME}/disable"), ("POST", f"{P}/{SOME}/enable")]


async def create(world, **kw):
    r = await world.tenant.post(P, policy_body(world, **kw))
    assert r.status_code == 201, r.text
    return r.json()


async def raw_post(tenant, path, content: bytes, method="POST", content_type="application/json"):
    headers = {**tenant.mutate_headers(), "Content-Type": content_type}
    return await tenant.client.request(method, path, content=content, headers=headers)


# ------------------------------------------------------------------ authentication
@pytest.mark.parametrize("method,path", ROUTES)
async def test_every_policy_route_requires_an_administrator(new_client, method, path):
    r = await new_client().request(method, path, json={} if method != "GET" else None)
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("method,path", [r for r in ROUTES if r[0] != "GET"])
async def test_policy_mutations_need_origin_and_csrf(world, method, path):
    t = world.tenant
    t.client.headers.pop("Origin", None)
    for headers in ({"Origin": ORIGIN}, {"X-CSRF-Token": t.csrf}, {"Origin": "https://evil.example", "X-CSRF-Token": t.csrf}):
        r = await t.client.request(method, path, json=policy_body(world), headers=headers)
        assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert (await t.client.get(P)).json() == []


async def test_agent_credentials_do_not_open_policy_routes(world, new_client):
    from tests.integration.conftest import issue_credential
    cred = await issue_credential(world.tenant, world.scout["id"])
    assert (await new_client().get(P, headers={"Authorization": f"Bearer {cred['token']}"})).status_code == 401


# ------------------------------------------------------------------ create and read
async def test_create_get_list(world):
    t = world.tenant
    body = policy_body(world, description="reads the catalogue")
    r = await t.post(P, body)
    assert r.status_code == 201
    pol = r.json()
    assert pol["version"] == 1 and pol["enabled"] is True and pol["created_by"] == str(t.admin_id)
    assert pol["service_id"] == world.service_id and pol["description"] == "reads the catalogue"
    assert pol["target"] == {"agent_ids": [world.scout["id"]], "operation_ids": ["products.read"]}
    assert pol["rules"] == ALLOW_ALL
    assert (await t.client.get(f"{P}/{pol['id']}")).json() == pol
    assert [p["id"] for p in (await t.client.get(P)).json()] == [pol["id"]]
    assert [p["id"] for p in (await t.client.get(P, params={"service_id": world.service_id})).json()] == [pol["id"]]
    assert (await t.client.get(P, params={"service_id": SOME})).json() == []
    for bad in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
        assert (await t.client.get(P, params=bad)).status_code == 422


async def test_target_is_stored_canonically(world):
    target = {"agent_ids": [world.scout["id"], world.assistant["id"]], "operation_ids": ["products.read", "orders.read"]}
    pol = (await world.tenant.post(P, {**policy_body(world, rules=ALLOW_ALL), "target": {"operation_ids": target["operation_ids"], "agent_ids": target["agent_ids"]}})).json()
    assert pol["target"]["operation_ids"] == sorted(target["operation_ids"])
    assert pol["target"]["agent_ids"] == sorted(target["agent_ids"])


async def test_duplicate_names_conflict_per_service(world):
    await create(world, name="same")
    r = await world.tenant.post(P, policy_body(world, name="same"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict_name"


# ------------------------------------------------------------------ reference validation
async def test_references_must_exist_in_the_administrators_organization(world, make_tenant, settings):
    other = await build_world(await make_tenant(), settings)
    t = world.tenant
    cases = {
        "unknown agent": policy_body(world, agent={"id": SOME}),
        "other organization's agent": policy_body(world, agent=other.scout),
        "unknown operation": policy_body(world, ops=("orders.nope",)),
        "one of two operations unknown": policy_body(world, ops=("products.read", "orders.nope")),
        "unknown service": {**policy_body(world), "service_id": SOME},
        "other organization's service": {**policy_body(world), "service_id": other.service_id},
    }
    results = {name: await t.post(P, body) for name, body in cases.items()}
    for name, r in results.items():
        assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_reference", name
    # another organization's record is indistinguishable from a missing one
    assert results["unknown agent"].json()["error"]["detail"] == results["other organization's agent"].json()["error"]["detail"]
    assert results["unknown service"].json()["error"]["detail"] == results["other organization's service"].json()["error"]["detail"]
    assert (await t.client.get(P)).json() == []


async def test_agent_type_restriction_must_match_the_targeted_agents(world):
    r = await world.tenant.post(P, policy_body(world) | {
        "target": {"agent_ids": [world.scout["id"]], "operation_ids": ["products.read"], "agent_type": "delegated"}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_policy"
    ok = await world.tenant.post(P, policy_body(world) | {
        "target": {"agent_ids": [world.assistant["id"]], "operation_ids": ["products.read"], "agent_type": "delegated"}})
    assert ok.status_code == 201


# ------------------------------------------------------------------ definition validation
@pytest.mark.parametrize(
    "rules,path",
    [
        ([{"id": "a", "effect": "grant", "conditions": []}], "rules[0].effect"),
        ([{"id": "a", "effect": "allow", "conditions": [{"field": "request.headers.x", "op": "eq", "value": "1"}]}], "rules[0].conditions[0].field"),
        ([{"id": "a", "effect": "allow", "conditions": [{"field": "request.query.x", "op": "regex", "value": ".*"}]}], "rules[0].conditions[0].op"),
        ([{"id": "a", "effect": "allow", "conditions": []}, {"id": "a", "effect": "deny", "conditions": []}], "rules[1].id"),
        ([{"id": "a", "effect": "allow", "conditions": [{"field": "request.query.x", "op": "gt", "value": "5"}]}], "rules[0].conditions[0].value"),
        ([{"id": "a", "effect": "allow", "conditions": [{"field": "request.query.x", "op": "gt", "value": True}]}], "rules[0].conditions[0].value"),
        ([{"id": "a", "effect": "allow", "conditions": [{"field": "request.query.x", "op": "eq", "value": 1.5}]}], "rules[0].conditions[0].value"),
        ([{"id": "a", "effect": "allow", "conditions": [{"field": "request.query.x", "op": "eq", "value_from": "request.query.y"}]}], "rules[0].conditions[0].value_from"),
        ([{"id": "a", "effect": "allow", "conditions": [{"field": "request.body.nope", "op": "exists", "value": True}]}], "rules[0].conditions[0].field"),
        ([], "rules"),
    ],
)
async def test_invalid_definitions_report_a_safe_location(world, rules, path):
    r = await world.tenant.post(P, policy_body(world, rules=rules))
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_policy"
    assert r.json()["error"]["detail"].startswith(path)


async def test_rules_are_checked_against_registered_endpoint_metadata(world):
    t = world.tenant
    refund_rules = [{"id": "big", "effect": "review", "conditions": [{"field": "request.body.amount_cents", "op": "gt", "value": 5000}]},
                    {"id": "ok", "effect": "allow", "conditions": []}]
    assert (await t.post(P, policy_body(world, agent=world.assistant, ops=("orders.refund",), rules=refund_rules))).status_code == 201
    # a body field is meaningless for an operation without a request schema, or for a mix with one
    for ops in (("products.read",), ("orders.refund", "orders.read")):
        r = await t.post(P, policy_body(world, ops=ops, rules=refund_rules))
        assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_policy", ops
    wrong_type = [{"id": "x", "effect": "review", "conditions": [{"field": "request.body.amount_cents", "op": "eq", "value": "5000"}]}]
    assert (await t.post(P, policy_body(world, ops=("orders.refund",), rules=wrong_type))).status_code == 422
    resource_rule = [{"id": "x", "effect": "allow", "conditions": [{"field": "resource.owner_id", "op": "eq", "value_from": "principal.delegated_user_id"}]}]
    assert (await t.post(P, policy_body(world, agent=world.assistant, ops=("orders.read",), rules=resource_rule))).status_code == 201
    assert (await t.post(P, policy_body(world, agent=world.assistant, ops=("products.read",), rules=resource_rule))).status_code == 422
    path_rule = [{"id": "x", "effect": "allow", "conditions": [{"field": "request.path.nope", "op": "eq", "value": "1"}]}]
    assert (await t.post(P, policy_body(world, ops=("orders.read",), rules=path_rule))).status_code == 422


async def test_error_details_never_echo_input(world):
    secret = "ECHO-ME-SECRET-1"
    for rules in ([{"id": secret, "effect": "allow", "conditions": []}],
                  [{"id": "a", "effect": secret, "conditions": []}],
                  [{"id": "a", "effect": "allow", "conditions": [{"field": secret, "op": "eq", "value": "x"}]}]):
        r = await world.tenant.post(P, policy_body(world, rules=rules))
        assert r.status_code == 422 and secret not in r.text


# ------------------------------------------------------------------ strict request parsing
async def test_duplicate_json_keys_are_rejected_everywhere(world):
    t = world.tenant
    good = json.dumps(policy_body(world))
    dup_top = good[:-1] + ', "name": "other"}'
    dup_nested = good.replace('"effect": "allow"', '"effect": "allow", "effect": "deny"')
    for raw in (dup_top, dup_nested):
        r = await raw_post(t, P, raw.encode())
        assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error", raw[:60]
    assert (await t.client.get(P)).json() == []
    pol = await create(world)
    r = await raw_post(t, f"{P}/{pol['id']}", b'{"expected_version": 1, "expected_version": 2, "name": "x"}', "PATCH")
    assert r.status_code == 422
    r = await raw_post(t, f"{P}/{pol['id']}/disable", b'{"expected_version": 1, "expected_version": 1}')
    assert r.status_code == 422
    assert (await t.client.get(f"{P}/{pol['id']}")).json()["version"] == 1


@pytest.mark.parametrize(
    "raw,content_type",
    [(b'{"x": NaN}', "application/json"), (b"[]", "application/json"), (b"null", "application/json"), (b"", "application/json"),
     (b"\xff", "application/json"), (b"{" * 20, "application/json"), (b'{"a":' + b"1" * 70000 + b"}", "application/json"),
     (b"{}", "text/plain"), (b"{}", "application/x-www-form-urlencoded")],
)
async def test_malformed_bodies_are_rejected(world, raw, content_type):
    r = await raw_post(world.tenant, P, raw, content_type=content_type)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize("extra", [{"organization_id": SOME}, {"enabled": False}, {"version": 9}, {"created_by": SOME}, {"id": SOME}])
async def test_clients_cannot_set_server_controlled_fields(world, extra):
    r = await world.tenant.post(P, {**policy_body(world), **extra})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"


# ------------------------------------------------------------------ versions and concurrency
async def test_version_increments_on_every_effective_change(world):
    t = world.tenant
    pol = await create(world)
    assert pol["version"] == 1
    r = await t.patch(f"{P}/{pol['id']}", {"expected_version": 1, "name": "renamed"})
    assert (r.status_code, r.json()["version"], r.json()["name"]) == (200, 2, "renamed")
    r = await t.post(f"{P}/{pol['id']}/disable", {"expected_version": 2})
    assert (r.status_code, r.json()["version"], r.json()["enabled"]) == (200, 3, False)
    r = await t.post(f"{P}/{pol['id']}/enable", {"expected_version": 3})
    assert (r.status_code, r.json()["version"], r.json()["enabled"]) == (200, 4, True)
    new_rules = [{"id": "open", "effect": "allow", "conditions": []}, {"id": "stop", "effect": "deny", "conditions": [
        {"field": "action.method", "op": "eq", "value": "DELETE"}]}]
    r = await t.patch(f"{P}/{pol['id']}", {"expected_version": 4, "rules": new_rules})
    assert (r.status_code, r.json()["version"], len(r.json()["rules"])) == (200, 5, 2)
    r = await t.patch(f"{P}/{pol['id']}", {"expected_version": 5, "description": "now described"})
    assert r.json()["version"] == 6
    r = await t.patch(f"{P}/{pol['id']}", {"expected_version": 6, "description": None})
    assert (r.json()["version"], r.json()["description"]) == (7, None)  # explicit null clears the description


async def test_changes_that_change_nothing_do_not_bump_the_version_or_audit(world, engine):
    t = world.tenant
    pol = await create(world, description="d")
    same = await t.patch(f"{P}/{pol['id']}", {"expected_version": 1, "name": pol["name"], "description": "d",
                                                  "target": pol["target"], "rules": pol["rules"]})
    assert same.status_code == 200 and same.json() == pol
    reordered = {"operation_ids": pol["target"]["operation_ids"], "agent_ids": pol["target"]["agent_ids"]}
    assert (await t.patch(f"{P}/{pol['id']}", {"expected_version": 1, "target": reordered})).json()["version"] == 1
    async with engine.connect() as c:
        n = (await c.execute(text("select count(*) from audit_events where target_id = :i and event_type like 'policy.%'"), {"i": uuid.UUID(pol["id"])})).scalar_one()
    assert n == 1  # only the creation
    for action in ("enable",):  # already enabled
        r = await t.post(f"{P}/{pol['id']}/{action}", {"expected_version": 1})
        assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_transition"
    await t.post(f"{P}/{pol['id']}/disable", {"expected_version": 1})
    r = await t.post(f"{P}/{pol['id']}/disable", {"expected_version": 2})
    assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_transition"
    assert (await t.client.get(f"{P}/{pol['id']}")).json()["version"] == 2


async def test_stale_versions_are_rejected_and_change_nothing(world):
    t = world.tenant
    pol = await create(world)
    await t.patch(f"{P}/{pol['id']}", {"expected_version": 1, "name": "winner"})
    for path, method, body in [
        (f"{P}/{pol['id']}", "PATCH", {"expected_version": 1, "name": "loser"}),
        (f"{P}/{pol['id']}/disable", "POST", {"expected_version": 1}),
        (f"{P}/{pol['id']}/enable", "POST", {"expected_version": 99}),
    ]:
        r = await (t.patch(path, body) if method == "PATCH" else t.post(path, body))
        assert r.status_code == 409 and r.json()["error"]["code"] == "version_conflict", path
    current = (await t.client.get(f"{P}/{pol['id']}")).json()
    assert (current["name"], current["version"], current["enabled"]) == ("winner", 2, True)


@pytest.mark.parametrize("version", [None, 0, -1, "1", True, 1.0, 1.5, [1]])
async def test_expected_version_must_be_a_positive_integer(world, version):
    pol = await create(world)
    for path, method in ((f"{P}/{pol['id']}", "PATCH"), (f"{P}/{pol['id']}/disable", "POST")):
        body = {"name": "x"} if method == "PATCH" else {}
        if version is not None:
            body["expected_version"] = version
        r = await (world.tenant.patch(path, body) if method == "PATCH" else world.tenant.post(path, body))
        assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error", (path, version)
    assert (await world.tenant.client.get(f"{P}/{pol['id']}")).json()["version"] == 1


async def test_concurrent_updates_with_the_same_version_admit_exactly_one(world, engine):
    t = world.tenant
    pol = await create(world)
    results = await asyncio.gather(*[
        t.patch(f"{P}/{pol['id']}", {"expected_version": 1, "name": f"writer-{i}"}) for i in range(6)
    ])
    assert sorted(r.status_code for r in results) == [200, 409, 409, 409, 409, 409]
    final = (await t.client.get(f"{P}/{pol['id']}")).json()
    assert final["version"] == 2
    winner = next(r.json() for r in results if r.status_code == 200)
    assert final["name"] == winner["name"]
    async with engine.connect() as c:
        n = (await c.execute(text("select count(*) from audit_events where target_id = :i and event_type = 'policy.updated'"), {"i": uuid.UUID(pol["id"])})).scalar_one()
    assert n == 1


async def test_concurrent_enable_and_disable_cannot_both_win(world):
    t = world.tenant
    pol = await create(world)
    results = await asyncio.gather(
        t.post(f"{P}/{pol['id']}/disable", {"expected_version": 1}), t.patch(f"{P}/{pol['id']}", {"expected_version": 1, "name": "x"}))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert (await t.client.get(f"{P}/{pol['id']}")).json()["version"] == 2


async def test_rename_to_an_existing_name_conflicts_without_a_version_bump(world):
    t = world.tenant
    a, b = await create(world, name="first"), await create(world, name="second")
    r = await t.patch(f"{P}/{b['id']}", {"expected_version": 1, "name": "first"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict_name"
    assert (await t.client.get(f"{P}/{b['id']}")).json()["version"] == 1 and a["name"] == "first"


async def test_immutable_and_server_controlled_fields_cannot_be_patched(world):
    pol = await create(world)
    for body in ({"service_id": SOME}, {"enabled": False}, {"version": 5}, {"created_by": SOME}, {"organization_id": SOME}, {}):
        r = await world.tenant.patch(f"{P}/{pol['id']}", {"expected_version": 1, **body})
        assert r.status_code == 422, body
    r = await world.tenant.patch(f"{P}/{pol['id']}", {"expected_version": 1, "target": None})
    assert r.status_code == 422
    assert (await world.tenant.client.get(f"{P}/{pol['id']}")).json()["version"] == 1


async def test_update_revalidates_references_and_metadata(world):
    pol = await create(world)
    bad_target = {"agent_ids": [SOME], "operation_ids": ["products.read"]}
    r = await world.tenant.patch(f"{P}/{pol['id']}", {"expected_version": 1, "target": bad_target})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_reference"
    bad_rules = [{"id": "x", "effect": "allow", "conditions": [{"field": "resource.owner_id", "op": "exists", "value": True}]}]
    r = await world.tenant.patch(f"{P}/{pol['id']}", {"expected_version": 1, "rules": bad_rules})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_policy"  # products.read has no resource context
    assert (await world.tenant.client.get(f"{P}/{pol['id']}")).json() == pol


# ------------------------------------------------------------------ organization isolation
async def test_policies_are_isolated_between_organizations(world, make_tenant, settings):
    other = await build_world(await make_tenant(), settings)
    mine = await create(world, name="shared-name")
    theirs = (await other.tenant.post(P, policy_body(other, name="shared-name"))).json()  # same name elsewhere is fine
    assert theirs["id"] != mine["id"]
    for method, path, body in [
        ("GET", f"{P}/{mine['id']}", None),
        ("PATCH", f"{P}/{mine['id']}", {"expected_version": 1, "name": "hijack"}),
        ("POST", f"{P}/{mine['id']}/disable", {"expected_version": 1}),
        ("POST", f"{P}/{mine['id']}/enable", {"expected_version": 1}),
    ]:
        t = other.tenant
        r = await (t.client.get(path) if method == "GET" else (t.patch(path, body) if method == "PATCH" else t.post(path, body)))
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", (method, path)
    assert [p["id"] for p in (await other.tenant.client.get(P)).json()] == [theirs["id"]]
    assert (await world.tenant.client.get(f"{P}/{mine['id']}")).json() == mine


# ------------------------------------------------------------------ audit
async def test_every_mutation_is_audited_with_a_reconstructable_definition(world, engine):
    t = world.tenant
    pol = await create(world, name="audited", description="v1")
    await t.patch(f"{P}/{pol['id']}", {"expected_version": 1, "rules": [{"id": "x", "effect": "deny", "conditions": []}]})
    await t.post(f"{P}/{pol['id']}/disable", {"expected_version": 2})
    await t.post(f"{P}/{pol['id']}/enable", {"expected_version": 3})
    final = (await t.client.get(f"{P}/{pol['id']}")).json()
    async with engine.connect() as c:
        rows = (await c.execute(text(
            "select event_type, actor_type, actor_id, target_type, metadata, details, request_id from audit_events "
            "where target_id = :i order by created_at, id"), {"i": uuid.UUID(pol["id"])})).all()
    assert [r.event_type for r in rows] == ["policy.created", "policy.updated", "policy.disabled", "policy.enabled"]
    assert all(r.actor_type == "admin" and r.actor_id == t.admin_id and r.target_type == "policy" and r.request_id for r in rows)
    assert [(r.metadata.get("version_from"), r.metadata["version_to"]) for r in rows] == [(None, 1), (1, 2), (2, 3), (3, 4)]
    assert rows[0].details["rules"] == pol["rules"] and rows[0].details["description"] == "v1" and rows[0].details["enabled"] is True
    assert rows[1].details["rules"] == [{"id": "x", "effect": "deny", "conditions": []}]  # the change is reconstructable
    assert rows[2].details["enabled"] is False and rows[3].details["enabled"] is True
    last = rows[-1].details
    assert (last["name"], last["description"], last["enabled"], last["target"], last["rules"]) == (
        final["name"], final["description"], final["enabled"], final["target"], final["rules"])
    for r in rows:
        assert "token" not in json.dumps(r.details) and "password" not in json.dumps(r.details)


async def test_audit_failure_rolls_back_policy_mutations(world, engine, monkeypatch):
    t = world.tenant
    pol = await create(world)

    async def broken(*args, **kwargs):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr(audit, "record", broken)
    assert (await t.post(P, policy_body(world, name="ghost"))).status_code == 500
    assert (await t.patch(f"{P}/{pol['id']}", {"expected_version": 1, "name": "ghost-rename"})).status_code == 500
    assert (await t.post(f"{P}/{pol['id']}/disable", {"expected_version": 1})).status_code == 500
    monkeypatch.undo()
    current = (await t.client.get(f"{P}/{pol['id']}")).json()
    assert (current["name"], current["version"], current["enabled"]) == (pol["name"], 1, True)
    assert [p["name"] for p in (await t.client.get(P)).json()] == [pol["name"]]


# ------------------------------------------------------------------ surface
async def test_there_is_no_delete_no_evaluation_endpoint_and_no_context_input(world):
    pol = await create(world)
    t = world.tenant
    assert (await t.client.delete(f"{P}/{pol['id']}", headers=t.mutate_headers())).status_code == 405
    assert (await t.client.put(f"{P}/{pol['id']}", json={}, headers=t.mutate_headers())).status_code == 405
    for path in (f"{P}/evaluate", f"{P}/{pol['id']}/evaluate", "/api/v1/authorize", "/api/v1/decisions"):
        r = await t.post(path, {"context": {}})
        assert r.status_code in (404, 405, 422), path
    assert (await t.client.get(f"{P}/{pol['id']}")).status_code == 200


async def test_registry_sensitive_endpoint_updates_stay_rejected_when_policies_exist(world):
    await create(world, agent=world.assistant, ops=("orders.read",), rules=[
        {"id": "o", "effect": "allow", "conditions": [{"field": "resource.owner_id", "op": "eq", "value_from": "principal.delegated_user_id"}]}])
    eps = (await world.tenant.client.get(f"/api/v1/services/{world.service_id}/endpoints")).json()
    ep = next(e for e in eps if e["operation_id"] == "orders.read")
    r = await world.tenant.patch(f"/api/v1/services/{world.service_id}/endpoints/{ep['id']}", {"resource_context": None})
    assert r.status_code == 422
