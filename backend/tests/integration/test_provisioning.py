import os

import pytest
from sqlalchemy import text

from app.identity.provisioning import provision_admin
from app.organizations.seed import seed_demo_organization
from tests.integration.conftest import run_command
from app.core.database import create_session_factory

pytestmark = pytest.mark.integration
PW = "first-test-password-1"


async def clean(engine):
    async with engine.begin() as conn:
        await conn.execute(text("truncate organizations cascade"))
    async with create_session_factory(engine)() as s:
        await seed_demo_organization(s)


async def test_provision_function_create_unchanged_mismatch_and_update(engine, migrated_database):
    await clean(engine)
    factory = create_session_factory(engine)
    async with factory() as s:
        assert (await provision_admin(s, "root", PW)).outcome == "created"
        await s.commit()
    async with factory() as s:
        assert (await provision_admin(s, "root", PW)).outcome == "unchanged"
        mismatch = await provision_admin(s, "root", "a-different-password-2")
        assert (mismatch.outcome, mismatch.exit_code) == ("password_mismatch", 3)
        await s.commit()
    async with engine.connect() as c:
        stored = (await c.execute(text("select password_hash from administrators"))).scalar_one()
        events = [r[0] for r in await c.execute(text("select event_type from audit_events order by created_at"))]
    assert stored.startswith("$argon2id$") and PW not in stored  # mismatch left the account untouched
    assert events == ["admin.provisioned"]

    async with engine.begin() as conn:  # a live session must die when the password is replaced
        await conn.execute(text(
            "insert into admin_sessions (organization_id, administrator_id, token_hash, expires_at) "
            "select organization_id, id, repeat('a',64), now() + interval '1 hour' from administrators"))
    async with factory() as s:
        assert (await provision_admin(s, "root", "a-different-password-2", update_password=True)).outcome == "password_updated"
        await s.commit()
    async with engine.connect() as c:
        revoked = (await c.execute(text("select revoked_at is not null from admin_sessions"))).scalar_one()
    assert revoked is True


def run_cli(env_extra):
    env = {**os.environ, **env_extra}
    import subprocess, sys
    return subprocess.run([sys.executable, "-m", "app.cli", "provision-admin"], capture_output=True, text=True, env=env, timeout=60)


async def test_cli_idempotent_and_never_prints_the_password(engine, migrated_database):
    await clean(engine)
    env = {"ADMIN_USERNAME": "cli-admin", "ADMIN_PASSWORD": PW}
    first, second = run_cli(env), run_cli(env)
    assert (first.returncode, first.stdout.strip()) == (0, "administrator: created")
    assert (second.returncode, second.stdout.strip()) == (0, "administrator: unchanged")
    wrong = run_cli({**env, "ADMIN_PASSWORD": "some-other-password-3"})
    assert wrong.returncode == 3 and "mismatch" in wrong.stdout
    for result in (first, second, wrong):
        assert PW not in result.stdout + result.stderr and "some-other-password-3" not in result.stdout + result.stderr


@pytest.mark.parametrize("env", [
    {"ADMIN_USERNAME": "Bad Name", "ADMIN_PASSWORD": PW},
    {"ADMIN_USERNAME": "ok-admin", "ADMIN_PASSWORD": "short"},
    {"ADMIN_USERNAME": "ok-admin", "ADMIN_PASSWORD": "CHANGE_ME_admin_password"},
    {"ADMIN_USERNAME": "ok-admin", "ADMIN_PASSWORD": "x" * 129},
])
async def test_cli_rejects_invalid_configuration_without_echoing_it(env):
    result = run_cli(env)
    assert result.returncode == 2 and "Invalid configuration" in result.stderr
    assert env["ADMIN_PASSWORD"] not in result.stdout + result.stderr
    assert env["ADMIN_USERNAME"] not in result.stdout + result.stderr
