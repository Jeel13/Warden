import base64
import time

import jwt
import pytest
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from sqlalchemy import text

from merchant_hub.database import init_schema
from merchant_hub.passwords import hash_password, verify_password
from tests.conftest import as_customer

A = "/internal/identity/assertions"
CS = "8f14e45f-ceea-467a-a1f3-9b1a1e3e8d2b"


@pytest.fixture
def public_key(settings):
    pem = base64.b64decode(settings.merchanthub_identity_signing_key.get_secret_value())
    return load_pem_private_key(pem, password=None).public_key()


@pytest.fixture
def pw(settings):
    return settings.merchanthub_demo_customer_001_password.get_secret_value()


def login(client, username, password, purpose="consent", cs=CS):
    body = {"username": username, "password": password, "purpose": purpose}
    if cs is not None:
        body["consent_session_id"] = cs
    return client.post(A, json=body)


async def test_valid_login_returns_a_short_lived_signed_bound_assertion(client, pw, public_key, settings):
    r = await login(client, "customer_001", pw)
    assert r.status_code == 200
    token = r.json()["assertion"]
    assert jwt.get_unverified_header(token)["alg"] == "EdDSA"
    claims = jwt.decode(token, public_key, algorithms=["EdDSA"], audience=settings.identity_audience, issuer=settings.identity_issuer)
    assert claims["sub"] == "customer_001" and claims["purpose"] == "consent" and claims["cs"] == CS
    assert 0 < claims["exp"] - claims["iat"] <= 60 and abs(claims["iat"] - time.time()) < 5 and len(claims["jti"]) == 32
    assert pw not in r.text
    second = jwt.decode((await login(client, "customer_001", pw)).json()["assertion"], public_key, algorithms=["EdDSA"], audience="warden")
    assert second["jti"] != claims["jti"]


async def test_management_assertions_carry_no_consent_binding(client, pw, public_key):
    r = await login(client, "customer_001", pw, purpose="manage", cs=None)
    claims = jwt.decode(r.json()["assertion"], public_key, algorithms=["EdDSA"], audience="warden")
    assert claims["purpose"] == "manage" and "cs" not in claims


async def test_failures_are_generic(client, pw, engine):
    async with engine.begin() as c:
        await c.execute(text("update customers set status = 'suspended' where id = 'customer_002'"))
    pw2 = None
    responses = [await login(client, "customer_001", "wrong-password-123"), await login(client, "nobody", pw),
                 await login(client, "customer_002", "anything-at-all"), await login(client, "Customer_001", pw),
                 await login(client, "../x", pw)]
    assert {r.status_code for r in responses} == {401}
    assert len({r.text for r in responses}) == 1


async def test_suspended_customers_cannot_obtain_assertions(client, settings, engine):
    async with engine.begin() as c:
        await c.execute(text("update customers set status = 'suspended' where id = 'customer_001'"))
    assert (await login(client, "customer_001", settings.merchanthub_demo_customer_001_password.get_secret_value())).status_code == 401


@pytest.mark.parametrize("body", [
    {"username": "customer_001", "password": "x", "purpose": "consent"},                      # consent without session
    {"username": "customer_001", "password": "x", "purpose": "manage", "consent_session_id": CS},
    {"username": "customer_001", "password": "x", "purpose": "admin", "consent_session_id": CS},
    {"username": "customer_001", "password": "x", "purpose": "consent", "consent_session_id": "not-a-uuid"},
    {"username": "customer_001", "password": "x", "purpose": "consent", "consent_session_id": CS, "sub": "customer_002"},
    {"username": "customer_001", "purpose": "consent", "consent_session_id": CS},
    {"username": "", "password": "x", "purpose": "manage"},
])
async def test_malformed_assertion_requests(client, body):
    assert (await client.post(A, json=body)).status_code == 422


async def test_the_assertion_route_requires_the_service_credential(anon, pw):
    assert (await login(anon, "customer_001", pw)).status_code == 401


async def test_passwords_are_stored_as_scrypt_hashes(engine, settings):
    async with engine.connect() as c:
        rows = (await c.execute(text("select id, password_hash from customers order by id"))).all()
    assert all(r.password_hash.startswith("scrypt$") for r in rows)
    for r in rows:
        assert settings.merchanthub_demo_customer_001_password.get_secret_value() not in r.password_hash
    assert verify_password(rows[0].password_hash, settings.merchanthub_demo_customer_001_password.get_secret_value())
    assert not verify_password(rows[0].password_hash, settings.merchanthub_demo_customer_002_password.get_secret_value())
    assert not verify_password(None, "x") and not verify_password("garbage", "x")
    assert hash_password("same") != hash_password("same")


async def test_entitlements_reflect_current_state(client, engine):
    r = await client.get("/internal/context/customers/customer_001/entitlements")
    assert r.json() == {"subject": "customer_001", "status": "active",
                        "operations": ["customers.read", "orders.read", "orders.refund", "orders.tracking", "products.read"]}
    async with engine.begin() as c:
        await c.execute(text("update customers set refunds_enabled = false where id = 'customer_001'"))
    assert "orders.refund" not in (await client.get("/internal/context/customers/customer_001/entitlements")).json()["operations"]
    async with engine.begin() as c:
        await c.execute(text("update customers set status = 'suspended' where id = 'customer_001'"))
    assert (await client.get("/internal/context/customers/customer_001/entitlements")).json()["operations"] == []
    assert (await client.get("/internal/context/customers/nobody/entitlements")).status_code == 404


async def test_delegated_execution_rechecks_current_entitlements(client, engine):
    c1 = as_customer("customer_001")
    async with engine.begin() as c:
        await c.execute(text("update customers set refunds_enabled = false where id = 'customer_001'"))
    r = await client.post("/orders/1042/refund", json={"amount_cents": 100, "currency": "USD"},
                          headers={**c1, "Idempotency-Key": "k" * 20})
    assert r.status_code == 403 and r.json()["error"]["code"] == "not_entitled"
    assert (await client.get("/orders/1042", headers=c1)).status_code == 200  # reads still entitled
    async with engine.begin() as c:
        await c.execute(text("update customers set status = 'suspended' where id = 'customer_001'"))
    assert (await client.get("/orders/1042", headers=c1)).status_code == 403
    assert (await client.get("/orders/1042")).status_code == 200  # independent callers are unaffected
    async with engine.connect() as c:
        assert (await c.execute(text("select count(*) from refunds"))).scalar_one() == 0


async def test_init_schema_upgrades_an_old_customers_table(engine, settings):
    async with engine.begin() as c:
        await c.execute(text("alter table customers drop column password_hash, drop column status, drop column refunds_enabled"))
    await init_schema(engine)
    await init_schema(engine)
    async with engine.connect() as c:
        cols = {r[0] for r in await c.execute(text("select column_name from information_schema.columns where table_name = 'customers'"))}
        rows = (await c.execute(text("select status, refunds_enabled from customers"))).all()
    assert {"password_hash", "status", "refunds_enabled"} <= cols and {tuple(r) for r in rows} == {("active", True)}
