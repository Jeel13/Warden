import pytest

from app.core.config import load_settings
from tests.integration.guard import UnsafeTestEnvironment, assert_safe_for_integration


def test_guard_accepts_test_env_and_test_database(set_env):
    set_env(APP_ENV="test", POSTGRES_DB="warden_test")
    assert_safe_for_integration(load_settings())


@pytest.mark.parametrize(
    "overrides",
    [
        {"APP_ENV": "development", "POSTGRES_DB": "warden_test"},
        {"APP_ENV": "test", "POSTGRES_DB": "warden"},
        {"APP_ENV": "production", "POSTGRES_DB": "warden_test", "POSTGRES_PASSWORD": "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6q7",
                                                                              "ADMIN_ALLOWED_ORIGINS": "https://admin.example"},
    ],
)
def test_guard_refuses_other_configurations(set_env, overrides):
    set_env(**overrides)
    with pytest.raises(UnsafeTestEnvironment):
        assert_safe_for_integration(load_settings())
