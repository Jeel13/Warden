import pytest

from app.core.config import ConfigurationError, load_settings
from app.core.errors import ApiError, error_body
from app.core.logging import ALLOWED_FIELDS


@pytest.mark.parametrize("value", [None, "", "short", "CHANGE_ME_merchanthub_service_credential", "changeme" * 5, "x" * 31])
def test_service_credential_is_required_and_validated_without_echo(set_env, value):
    set_env(MERCHANTHUB_SERVICE_CREDENTIAL=value)
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "MERCHANTHUB_SERVICE_CREDENTIAL" in str(info.value)
    if value:
        assert value not in str(info.value)


def test_service_credential_is_secret_in_reprs(set_env):
    set_env()
    settings = load_settings()
    assert settings.merchanthub_service_credential.get_secret_value() not in repr(settings)


def test_extra_error_fields_are_trusted_additions():
    body = error_body("access_denied", "rid", extra={"reason_code": "no_matching_allow", "explanation": "x"})["error"]
    assert body["reason_code"] == "no_matching_allow" and body["message"] == "Access denied."
    assert ApiError("approval_required", extra={"reason_code": "review_required"}).status == 403


def test_security_log_fields_are_whitelisted():
    assert {"event", "reason", "request_id"} <= set(ALLOWED_FIELDS)
