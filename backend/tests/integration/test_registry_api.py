import uuid

import pytest
from sqlalchemy import text

from tests.integration.conftest import ORIGIN

pytestmark = pytest.mark.integration
S = "/api/v1/services"
SOME = str(uuid.uuid4())
AUTH = {"type": "bearer", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL"}
CTX = {"resource_type": "order", "id_param": "order_id", "context_path": "/internal/context/orders/{order_id}"}
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["amount_cents"],
          "properties": {"amount_cents": {"type": "integer", "minimum": 1}}}

ROUTES = [
    ("POST", S), ("GET", S), ("GET", f"{S}/{SOME}"), ("PATCH", f"{S}/{SOME}"),
    ("POST", f"{S}/{SOME}/endpoints"), ("GET", f"{S}/{SOME}/endpoints"),
    ("GET", f"{S}/{SOME}/endpoints/{SOME}"), ("PATCH", f"{S}/{SOME}/endpoints/{SOME}"),
]


def service_body(slug="merchanthub", url=None, **over):
    from tests.integration.test_registry import ORIGIN as UPSTREAM
    return {"name": "MerchantHub", "slug": slug, "upstream_base_url": url or UPSTREAM, "auth_config": AUTH, **over}


def endpoint_body(op="orders.read", method="GET", tmpl="/orders/{order_id}", **over):
    return {"operation_id": op, "method": method, "path_template": tmpl, "risk_level": "low", **over}


@pytest.mark.parametrize("method,path", ROUTES)
async def test_every_registry_route_requires_an_administrator(new_client, method, path):
    r = await new_client().request(method, path, json={} if method in ("POST", "PATCH") else None)
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("method,path", [r for r in ROUTES if r[0] in ("POST", "PATCH")])
async def test_registry_mutations_need_csrf_and_origin(make_tenant, method, path):
    t = await make_tenant()
    t.client.headers.pop("Origin", None)
    for headers in ({"Origin": ORIGIN}, {"X-CSRF-Token": t.csrf}, {"Origin": "https://evil.example", "X-CSRF-Token": t.csrf}):
        r = await t.client.request(method, path, json=service_body(), headers=headers)
        assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert (await t.client.get(S)).json() == []


async def test_agent_credentials_do_not_open_registry_routes(make_tenant, new_client):
    from tests.integration.conftest import issue_credential, register_agent
    t = await make_tenant()
    cred = await issue_credential(t, (await register_agent(t))["id"])
    c = new_client()
    r = await c.get(S, headers={"Authorization": f"Bearer {cred['token']}"})
    assert r.status_code == 401


async def test_register_and_read_services_and_endpoints(make_tenant):
    t = await make_tenant()
    r = await t.post(S, service_body())
    assert r.status_code == 201
    service = r.json()
    assert service["upstream_base_url"] == "http://merchant-hub:9000" and service["enabled"] is True
    assert "organization_id" not in service
    assert (await t.client.get(f"{S}/{service['id']}")).json() == service
    assert [s["id"] for s in (await t.client.get(S)).json()] == [service["id"]]

    r = await t.post(f"{S}/{service['id']}/endpoints", endpoint_body(resource_context=CTX, request_schema=SCHEMA))
    assert r.status_code == 201
    ep = r.json()
    assert ep["resource_context"] == CTX and ep["request_schema"]["required"] == ["amount_cents"]  # allowed at creation
    assert (await t.client.get(f"{S}/{service['id']}/endpoints/{ep['id']}")).json() == ep
    assert [e["id"] for e in (await t.client.get(f"{S}/{service['id']}/endpoints")).json()] == [ep["id"]]


async def test_organization_comes_only_from_the_administrator(make_tenant):
    a, b = await make_tenant(), await make_tenant()
    r = await a.post(S, service_body(organization_id=str(b.org_id)))
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    service = (await a.post(S, service_body())).json()
    ep = (await a.post(f"{S}/{service['id']}/endpoints", endpoint_body())).json()
    assert (await b.client.get(S)).json() == []
    for method, path, body in [
        ("GET", f"{S}/{service['id']}", None), ("PATCH", f"{S}/{service['id']}", {"enabled": False}),
        ("GET", f"{S}/{service['id']}/endpoints", None), ("POST", f"{S}/{service['id']}/endpoints", endpoint_body(op="x.read", tmpl="/x")),
        ("GET", f"{S}/{service['id']}/endpoints/{ep['id']}", None),
        ("PATCH", f"{S}/{service['id']}/endpoints/{ep['id']}", {"enabled": False}),
    ]:
        r = await (b.client.get(path) if method == "GET" else (b.patch(path, body) if method == "PATCH" else b.post(path, body)))
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", (method, path)
    assert (await b.post(S, service_body())).status_code == 201  # same slug is fine in another organization
    assert (await a.client.get(f"{S}/{service['id']}")).json()["enabled"] is True


@pytest.mark.parametrize("url", [
    "http://evil.example", "http://merchant-hub:9001", "https://merchant-hub:9000", "http://u:p@merchant-hub:9000",
    "http://merchant-hub:9000/x", "http://merchant-hub:9000?a=1", "http://169.254.169.254", "file:///etc/passwd",
])
async def test_destination_restriction_through_the_api(make_tenant, url):
    t = await make_tenant()
    r = await t.post(S, service_body(url=url))
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_destination"
    assert (await t.client.get(S)).json() == []


async def test_auth_config_must_be_a_reference(make_tenant):
    t = await make_tenant()
    for auth in ({"type": "bearer", "secret_ref": "env:POSTGRES_PASSWORD"}, {"type": "bearer", "token": "plaintext-secret"}):
        r = await t.post(S, service_body(auth_config=auth))
        assert r.status_code == 422 and "plaintext-secret" not in r.text


async def test_duplicates_and_overlapping_routes(make_tenant):
    t = await make_tenant()
    service = (await t.post(S, service_body())).json()
    assert (await t.post(S, service_body())).json()["error"]["code"] == "conflict_slug"
    base = f"{S}/{service['id']}/endpoints"
    assert (await t.post(base, endpoint_body())).status_code == 201
    assert (await t.post(base, endpoint_body(tmpl="/other/{id}"))).json()["error"]["code"] == "conflict_operation_id"
    assert (await t.post(base, endpoint_body(op="b.read", tmpl="/orders/{id}"))).json()["error"]["code"] == "conflict_route"
    r = await t.post(base, endpoint_body(op="b.read", tmpl="/orders/export"))
    assert r.status_code == 422 and r.json()["error"]["code"] == "ambiguous_route"
    assert len((await t.client.get(base)).json()) == 1


async def test_immutable_fields_and_sensitive_configuration_cannot_be_updated(make_tenant, engine):
    t = await make_tenant()
    service = (await t.post(S, service_body())).json()
    base = f"{S}/{service['id']}/endpoints"
    ep = (await t.post(base, endpoint_body(resource_context=CTX, request_schema=SCHEMA))).json()
    for field, value in (("slug", "other"), ("upstream_base_url", "http://evil.example"), ("auth_config", AUTH),
                         ("organization_id", str(uuid.uuid4()))):
        r = await t.patch(f"{S}/{service['id']}", {field: value})
        assert r.status_code == 422, field
    for body in (
        {"resource_context": None}, {"resource_context": {**CTX, "context_path": "/internal/x/{order_id}"}},
        {"request_schema": None}, {"request_schema": {**SCHEMA, "required": []}},
        {"enabled": False, "resource_context": None},  # a mixed body must not partially apply
        {"method": "DELETE"}, {"path_template": "/x"}, {"operation_id": "a.b"}, {"service_id": SOME}, {},
    ):
        r = await t.patch(f"{base}/{ep['id']}", body)
        assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error", body
    unchanged = (await t.client.get(f"{base}/{ep['id']}")).json()
    assert unchanged == ep  # nothing moved, including `enabled` in the mixed body
    async with engine.connect() as c:
        events = (await c.execute(text("select count(*) from audit_events where event_type = 'registry.endpoint_updated'"))).scalar_one()
    assert events == 0


async def test_allowed_updates_and_audit_trail(make_tenant, engine):
    t = await make_tenant()
    service = (await t.post(S, service_body())).json()
    base = f"{S}/{service['id']}/endpoints"
    ep = (await t.post(base, endpoint_body())).json()
    r = await t.patch(f"{S}/{service['id']}", {"enabled": False, "name": "Renamed", "timeout_ms": 2000})
    assert r.status_code == 200 and (r.json()["enabled"], r.json()["name"], r.json()["timeout_ms"]) == (False, "Renamed", 2000)
    r = await t.patch(f"{base}/{ep['id']}", {"enabled": False, "risk_level": "high"})
    assert r.status_code == 200 and (r.json()["enabled"], r.json()["risk_level"]) == (False, "high")
    assert (await t.patch(f"{base}/{ep['id']}", {"risk_level": "extreme"})).status_code == 422
    async with engine.connect() as c:
        rows = (await c.execute(text("select event_type, actor_type, actor_id, metadata::text from audit_events "
                                     "where organization_id = :o and event_type like 'registry.%' order by created_at"), {"o": t.org_id})).all()
    assert [r[0] for r in rows] == ["registry.service_created", "registry.endpoint_created",
                                    "registry.service_updated", "registry.endpoint_updated"]
    assert all(r[1] == "admin" and r[2] == t.admin_id for r in rows)
    assert "fields" in rows[2][3] and "timeout_ms" in rows[2][3]
