import os
import subprocess
import sys

import psycopg
import pytest

from app.core.config import load_settings
from app.core.database import create_engine, create_session_factory
from tests.integration.guard import TEST_DATABASE_NAME, UnsafeTestEnvironment, assert_safe_for_integration


@pytest.fixture(scope="session")
def settings():
    s = load_settings()
    try:
        assert_safe_for_integration(s)
    except UnsafeTestEnvironment as exc:
        pytest.exit(f"Refusing to run integration tests: {exc}", returncode=2)
    return s


@pytest.fixture(scope="session")
async def test_database(settings):
    """Reset the schema of the pre-provisioned warden_test database, as the runtime role.

    The database itself is created by `provision-databases --include-test-databases`.
    """
    try:
        conn = await psycopg.AsyncConnection.connect(
            dbname=TEST_DATABASE_NAME,
            user=settings.postgres_user,
            password=settings.postgres_password.get_secret_value(),
            host=settings.postgres_host,
            port=settings.postgres_port,
            autocommit=True,
            connect_timeout=5,
        )
    except psycopg.OperationalError:
        pytest.exit(
            "Cannot connect to warden_test. Run: docker compose run --rm backend-tools "
            "python -m app.cli provision-databases --include-test-databases",
            returncode=2,
        )
    async with conn:
        await conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        await conn.execute("CREATE SCHEMA public")
    return TEST_DATABASE_NAME


def run_command(*args: str) -> subprocess.CompletedProcess:
    """Run a CLI as documented: `alembic ...` directly, other tools as `python -m ...`."""
    command = list(args) if args[0] == "alembic" else [sys.executable, "-m", *args]
    return subprocess.run(command, capture_output=True, text=True, env=os.environ.copy(), timeout=60)


@pytest.fixture(scope="session")
async def migrated_database(test_database):
    result = run_command("alembic", "upgrade", "head")
    assert result.returncode == 0, result.stderr
    return test_database


@pytest.fixture(scope="session")
async def engine(settings, migrated_database):
    eng = create_engine(settings)
    yield eng
    await eng.dispose()


@pytest.fixture
async def session(engine):
    async with create_session_factory(engine)() as s:
        yield s
