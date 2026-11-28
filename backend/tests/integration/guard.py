"""Safety guard: integration tests may only touch the designated isolated test database."""

from app.core.config import AppEnv, Settings

TEST_DATABASE_NAME = "warden_test"


class UnsafeTestEnvironment(RuntimeError):
    pass


def assert_safe_for_integration(settings: Settings) -> None:
    if settings.app_env is not AppEnv.TEST:
        raise UnsafeTestEnvironment("integration tests require APP_ENV=test")
    if settings.postgres_db != TEST_DATABASE_NAME:
        raise UnsafeTestEnvironment(f"integration tests require POSTGRES_DB={TEST_DATABASE_NAME}")
