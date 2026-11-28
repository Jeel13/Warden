import hashlib
import logging

import pytest
from sqlalchemy import text

from tests.integration.conftest import ORIGIN, PASSWORD

pytestmark = pytest.mark.integration
LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"
LOGOUT = "/api/v1/auth/logout"


def session_cookie(client):
    return client.cookies.get("warden_session")


async def one(engine, sql, **params):
    async with engine.connect() as c:
        return (await c.execute(text(sql), params)).all()


async def test_login_sets_a_hardened_cookie_and_returns_session_info(make_tenant, engine):
    t = await make_tenant(logged_in=False)
    r = await t.login()
    assert r.status_code == 200
    body = r.json()
    assert body["administrator"]["username"] == t.username
    assert body["organization"]["id"] == str(t.org_id)
    assert len(body["csrf_token"]) == 64 and body["expires_at"]
    cookie = r.headers["set-cookie"].lower()
    assert "warden_session=wds_" in cookie
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert "max-age=28800" in cookie and "secure" not in cookie.replace("samesite", "")  # dev: not Secure
    flat = r.text
    for secret in (PASSWORD, "argon2", "password_hash", session_cookie(t.client)):
        assert secret not in flat
    me = await t.client.get(ME)
    assert me.status_code == 200 and me.json()["csrf_token"] == body["csrf_token"]
    assert "set-cookie" not in me.headers


async def test_only_hashes_are_stored(make_tenant, engine):
    t = await make_tenant()
    token = session_cookie(t.client)
    rows = await one(engine, "select token_hash from admin_sessions where administrator_id = :a", a=t.admin_id)
    assert rows == [(hashlib.sha256(token.encode()).hexdigest(),)]
    assert token not in rows[0][0]
    stored = (await one(engine, "select password_hash from administrators where id = :a", a=t.admin_id))[0][0]
    assert stored.startswith("$argon2id$") and PASSWORD not in stored
    dump = await one(engine, "select count(*) from admin_sessions where token_hash = :t", t=token)
    assert dump == [(0,)]  # the plaintext token is not stored anywhere in the session row


async def test_failures_are_generic_and_indistinguishable(make_tenant, new_client):
    t = await make_tenant(logged_in=False)
    disabled = await make_tenant(logged_in=False, enabled=False)
    c = new_client()
    attempts = [
        await c.post(LOGIN, json={"username": t.username, "password": "wrong-password-123"}),
        await c.post(LOGIN, json={"username": "nobody-here", "password": "wrong-password-123"}),
        await c.post(LOGIN, json={"username": disabled.username, "password": PASSWORD}),  # right password, disabled
    ]
    assert {r.status_code for r in attempts} == {401}
    shapes = {(r.json()["error"]["code"], r.json()["error"]["message"]) for r in attempts}
    assert shapes == {("invalid_credentials", "Invalid credentials.")}
    assert all("set-cookie" not in r.headers for r in attempts)


async def test_session_expiry_is_enforced_server_side(make_tenant, engine):
    t = await make_tenant()
    assert (await t.client.get(ME)).status_code == 200
    async with engine.begin() as c:
        await c.execute(text("update admin_sessions set created_at = now() - interval '9 hours', "
                             "expires_at = now() - interval '1 hour' where administrator_id = :a"), {"a": t.admin_id})
    r = await t.client.get(ME)
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"


async def test_session_lifetime_is_eight_hours(make_tenant, engine):
    t = await make_tenant()
    seconds = (await one(engine, "select extract(epoch from expires_at - created_at) from admin_sessions "
                                 "where administrator_id = :a", a=t.admin_id))[0][0]
    assert int(seconds) == 8 * 3600


async def test_logout_revokes_the_session_server_side(make_tenant, engine, new_client):
    t = await make_tenant()
    stolen = session_cookie(t.client)
    r = await t.post(LOGOUT)
    assert r.status_code == 204 and "warden_session=" in r.headers["set-cookie"]
    assert (await one(engine, "select revoked_at is not null from admin_sessions where administrator_id = :a", a=t.admin_id)) == [(True,)]
    replay = new_client()
    replay.cookies.set("warden_session", stolen)
    assert (await replay.get(ME)).status_code == 401  # the copied cookie is dead


async def test_disabling_the_administrator_ends_existing_sessions(make_tenant, engine):
    t = await make_tenant()
    async with engine.begin() as c:
        await c.execute(text("update administrators set enabled = false where id = :a"), {"a": t.admin_id})
    assert (await t.client.get(ME)).status_code == 401


@pytest.mark.parametrize(
    "case",
    ["no_origin", "foreign_origin", "origin_with_path", "null_origin", "no_csrf", "wrong_csrf", "other_sessions_csrf"],
)
async def test_state_changing_requests_need_origin_and_csrf(make_tenant, case):
    t, other = await make_tenant(), await make_tenant()
    headers = {"Origin": ORIGIN, "X-CSRF-Token": t.csrf}
    if case == "no_origin":
        headers.pop("Origin")
    elif case == "foreign_origin":
        headers["Origin"] = "https://evil.example"
    elif case == "origin_with_path":
        headers["Origin"] = ORIGIN + "/x"
    elif case == "null_origin":
        headers["Origin"] = "null"
    elif case == "no_csrf":
        headers.pop("X-CSRF-Token")
    elif case == "wrong_csrf":
        headers["X-CSRF-Token"] = "0" * 64
    elif case == "other_sessions_csrf":
        headers["X-CSRF-Token"] = other.csrf
    client = t.client
    client.headers.pop("Origin", None)  # use only the explicit headers
    r = await client.post(LOGOUT, headers=headers)
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert (await client.get(ME)).status_code == 200  # the session was not touched


async def test_login_checks_origin_and_safe_methods_do_not_need_csrf(make_tenant, new_client):
    t = await make_tenant(logged_in=False)
    for origin in (None, "https://evil.example"):
        c = new_client(origin)
        r = await c.post(LOGIN, json={"username": t.username, "password": PASSWORD})
        assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
        assert "set-cookie" not in r.headers
    await t.login()
    t.client.headers.pop("Origin", None)
    assert (await t.client.get(ME)).status_code == 200  # GET: no origin, no CSRF header


async def test_login_rate_limit(make_tenant, new_client, engine):
    t = await make_tenant(logged_in=False)
    other = await make_tenant(logged_in=False)
    c = new_client()
    for _ in range(5):
        r = await c.post(LOGIN, json={"username": t.username, "password": "wrong-password-123"})
        assert r.status_code == 401
    locked = await c.post(LOGIN, json={"username": t.username, "password": PASSWORD})  # correct, but locked out
    assert locked.status_code == 429 and locked.json()["error"]["code"] == "rate_limited"
    assert 0 < int(locked.headers["retry-after"]) <= 900
    assert "set-cookie" not in locked.headers
    assert (await other.login()).status_code == 200  # a different username is unaffected
    assert (await one(engine, "select count(*) from admin_sessions where administrator_id = :a", a=t.admin_id)) == [(0,)]


async def test_session_cookie_and_agent_bearer_are_not_interchangeable(make_tenant, new_client):
    t = await make_tenant()
    token = session_cookie(t.client)
    c = new_client()
    assert (await c.get(ME, headers={"Authorization": f"Bearer {token}"})).status_code == 401
    c.cookies.set("warden_session", "wda_" + token[4:])  # an agent-prefixed token in the session cookie
    assert (await c.get(ME)).status_code == 401
    c2 = new_client()
    c2.cookies.set("warden_session", "garbage")
    assert (await c2.get(ME)).status_code == 401


async def test_unauthenticated_me_uses_the_error_envelope(new_client):
    r = await new_client().get(ME)
    assert r.status_code == 401
    assert set(r.json()["error"]) == {"code", "message", "request_id"}


async def test_audit_events_and_absence_of_secrets(make_tenant, new_client, engine, caplog):
    t = await make_tenant(logged_in=False)
    c = new_client()
    with caplog.at_level(logging.DEBUG):
        await c.post(LOGIN, json={"username": t.username, "password": "wrong-password-123"})
        await c.post(LOGIN, json={"username": "unknown-user-xyz", "password": "wrong-password-123"})
        await t.login()
        token = session_cookie(t.client)
        await t.post(LOGOUT)
    events = await one(engine, "select event_type, actor_type, actor_id, organization_id, metadata::text, request_id is not null "
                               "from audit_events where organization_id = :o or (organization_id is null and event_type = 'auth.login_failed') "
                               "order by created_at", o=t.org_id)
    types = [e[0] for e in events]
    assert types.count("auth.login_succeeded") == 1 and types.count("auth.logout") == 1
    failed = [e for e in events if e[0] == "auth.login_failed"]
    assert any(e[3] == t.org_id and e[2] == t.admin_id for e in failed)  # matched user: attributed
    assert all(e[1] == "anonymous" for e in failed)
    everything = repr(await one(engine, "select * from audit_events"))
    for secret in (PASSWORD, "wrong-password-123", token, "unknown-user-xyz", t.csrf):
        assert secret not in everything, "secret in audit rows"
        assert secret not in caplog.text, "secret in logs"
    assert all(e[5] for e in events)  # request IDs recorded
