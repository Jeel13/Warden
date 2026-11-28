import pytest

from app.core.config import ConfigurationError, load_settings
from app.core.errors import CODE_STATUS, MESSAGES, ApiError

PROD = dict(APP_ENV="production", POSTGRES_PASSWORD="a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6q7")


def test_defaults(set_env):
    set_env()
    s = load_settings()
    assert s.allowed_origins == ("http://127.0.0.1:5173", "http://localhost:5173")
    assert (s.agent_credential_default_ttl_seconds, s.agent_credential_max_ttl_seconds) == (86400, 604800)


@pytest.mark.parametrize("value", ["*", "", "http://a.example/path", "http://u:p@a.example", "a.example", "http://a.example,*"])
def test_bad_allowed_origins_rejected(set_env, value):
    set_env(ADMIN_ALLOWED_ORIGINS=value)
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "ADMIN_ALLOWED_ORIGINS" in str(info.value)


def test_production_requires_https_origins(set_env):
    set_env(**PROD, ADMIN_ALLOWED_ORIGINS="http://admin.example")
    with pytest.raises(ConfigurationError):
        load_settings()
    set_env(**PROD, ADMIN_ALLOWED_ORIGINS="https://admin.example")
    assert load_settings().is_production


@pytest.mark.parametrize(
    "default,maximum",
    [("30", "604800"), ("86400", "30"), ("604801", "604800"), ("86400", "2592001"), ("abc", "604800")],
)
def test_ttl_bounds_enforced(set_env, default, maximum):
    set_env(AGENT_CREDENTIAL_DEFAULT_TTL_SECONDS=default, AGENT_CREDENTIAL_MAX_TTL_SECONDS=maximum)
    with pytest.raises(ConfigurationError):
        load_settings()


def test_every_status_mapped_code_has_a_fixed_message():
    for code in CODE_STATUS:
        assert code in MESSAGES
        assert ApiError(code).status == CODE_STATUS[code]
