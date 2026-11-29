from app.core.errors import CODE_STATUS, ApiError, error_body


def test_detail_is_additive_and_optional():
    assert set(error_body("invalid_policy", "rid")["error"]) == {"code", "message", "request_id"}
    body = error_body("invalid_policy", "rid", "rules[0].id: is a duplicate rule ID")["error"]
    assert body["detail"] == "rules[0].id: is a duplicate rule ID"


def test_new_policy_codes():
    assert (CODE_STATUS["invalid_policy"], CODE_STATUS["invalid_reference"], CODE_STATUS["version_conflict"]) == (422, 422, 409)
    assert ApiError("version_conflict").status == 409 and ApiError("invalid_policy", detail="x").detail == "x"
