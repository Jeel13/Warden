"""Database role isolation. Needs the administrator credentials (backend-tools service)."""

import psycopg
import pytest

from app.core.provisioning import AdminSettings, connect, load_admin_settings, provision

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def cfg(settings) -> AdminSettings:
    return load_admin_settings()


def can_connect(cfg: AdminSettings, dbname: str, user: str, password: str) -> bool:
    try:
        with connect(cfg, dbname, user=user, password=password) as conn:
            conn.execute("SELECT 1")
        return True
    except psycopg.OperationalError:
        return False


def warden_creds(cfg):
    return cfg.postgres_user, cfg.postgres_password.get_secret_value()


def hub_creds(cfg):
    return cfg.merchanthub_db_user, cfg.merchanthub_db_password.get_secret_value()


def test_each_role_reaches_only_its_own_databases(cfg):
    for db in ("warden", "warden_test"):
        assert can_connect(cfg, db, *warden_creds(cfg))
        assert not can_connect(cfg, db, *hub_creds(cfg))
    for db in ("merchanthub", "merchanthub_test"):
        assert can_connect(cfg, db, *hub_creds(cfg))
        assert not can_connect(cfg, db, *warden_creds(cfg))


def test_runtime_roles_are_not_privileged(cfg):
    with connect(cfg, "postgres") as conn:
        rows = conn.execute(
            "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
            "FROM pg_roles WHERE rolname = ANY(%s)",
            ([cfg.postgres_user, cfg.merchanthub_db_user],),
        ).fetchall()
    assert len(rows) == 2
    for row in rows:
        assert not any(row[1:]), row[0]


def test_runtime_role_cannot_create_roles_or_databases(cfg):
    with connect(cfg, "warden_test", *warden_creds(cfg)) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE ROLE sneaky LOGIN")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE DATABASE sneaky")


def test_public_cannot_connect_to_application_databases(cfg):
    with connect(cfg, "postgres") as admin:
        admin.execute("DROP ROLE IF EXISTS probe_role")
        admin.execute("CREATE ROLE probe_role LOGIN PASSWORD 'probe-password-not-a-secret-91'")
        try:
            for db in ("warden", "merchanthub", "postgres"):
                assert not can_connect(cfg, db, "probe_role", "probe-password-not-a-secret-91")
        finally:
            admin.execute("DROP ROLE probe_role")


def test_provisioning_is_idempotent_and_preserves_data(cfg):
    # An object created by the admin (like the foundation tables) keeps its rows and is handed
    # to the Warden role by provisioning, which can be re-run safely.
    with connect(cfg, "warden_test") as admin:
        admin.execute("DROP TABLE IF EXISTS preserve_probe")
        admin.execute("CREATE TABLE preserve_probe (x integer)")
        admin.execute("INSERT INTO preserve_probe VALUES (42)")
    for _ in range(2):
        provision(cfg, include_test_databases=True, log=lambda _msg: None)
    with connect(cfg, "warden_test", *warden_creds(cfg)) as conn:
        assert conn.execute("SELECT x FROM preserve_probe").fetchall() == [(42,)]
        owner = conn.execute("SELECT tableowner FROM pg_tables WHERE tablename = 'preserve_probe'").fetchone()
        assert owner == (cfg.postgres_user,)
        conn.execute("DROP TABLE preserve_probe")
