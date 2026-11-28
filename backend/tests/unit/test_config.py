import pytest

from app.core.config import AppEnv, ConfigurationError, load_settings

SECRET = "k3j9x-unit-test-value-not-a-placeholder"


def test_valid_development_settings(set_env):
    set_env()
    settings = load_settings()
    assert settings.app_env is AppEnv.DEVELOPMENT
    assert settings.docs_enabled is False
    assert settings.database_url.drivername == "postgresql+psycopg"
    assert SECRET not in repr(settings)


@pytest.mark.parametrize("missing", ["APP_ENV", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "POSTGRES_HOST"])
def test_missing_required_variable_fails(set_env, missing):
    set_env(**{missing: None})
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert missing in str(info.value)


@pytest.mark.parametrize("name", ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "POSTGRES_HOST"])
def test_empty_or_blank_value_fails(set_env, name):
    for value in ("", "   "):
        set_env(**{name: value})
        with pytest.raises(ConfigurationError):
            load_settings()


@pytest.mark.parametrize("app_env", ["development", "test", "production"])
@pytest.mark.parametrize("placeholder", ["CHANGE_ME_postgres_password", "changeme", "Password", "secret", "change-me-now"])
def test_placeholder_password_rejected_in_every_environment(set_env, app_env, placeholder):
    set_env(APP_ENV=app_env, POSTGRES_PASSWORD=placeholder)
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "POSTGRES_PASSWORD" in str(info.value)
    assert placeholder not in str(info.value)


def test_invalid_app_env_fails(set_env):
    set_env(APP_ENV="staging")
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "APP_ENV" in str(info.value)
    assert "staging" not in str(info.value)


def test_production_requires_long_password(set_env):
    set_env(APP_ENV="production", POSTGRES_PASSWORD="short-but-not-placeholder-1")
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "at least 32" in str(info.value)
    assert "short-but-not-placeholder-1" not in str(info.value)


def test_production_rejects_docs_enabled(set_env):
    set_env(APP_ENV="production", POSTGRES_PASSWORD="x" * 20 + "q9z8w7e6r5t4", DOCS_ENABLED="true")
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "DOCS_ENABLED" in str(info.value)


def test_valid_production_settings(set_env):
    set_env(APP_ENV="production", POSTGRES_PASSWORD="a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6q7",
            ADMIN_ALLOWED_ORIGINS="https://admin.example")
    assert load_settings().app_env is AppEnv.PRODUCTION


def test_invalid_port_and_log_level_fail(set_env):
    set_env(POSTGRES_PORT="0")
    with pytest.raises(ConfigurationError):
        load_settings()
    set_env(LOG_LEVEL="LOUD")
    with pytest.raises(ConfigurationError):
        load_settings()


def test_no_value_in_any_error_message(set_env):
    set_env(POSTGRES_PASSWORD="changeme", POSTGRES_HOST="secret-host-name", POSTGRES_PORT="notaport")
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "secret-host-name" not in str(info.value)
    assert "notaport" not in str(info.value)
