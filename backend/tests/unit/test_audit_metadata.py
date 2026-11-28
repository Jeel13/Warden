import pytest

from app.audit.service import validate_metadata


def test_flat_scalars_accepted():
    assert validate_metadata({"slug": "merchanthub", "count": 3, "ok": True, "none": None}) == {
        "slug": "merchanthub", "count": 3, "ok": True, "none": None}
    assert validate_metadata(None) == {}


@pytest.mark.parametrize(
    "bad",
    [
        {"password": "x"}, {"new_password": "x"}, {"token": "x"}, {"token_hash": "x"}, {"Authorization": "x"},
        {"session_cookie": "x"}, {"client_secret": "x"}, {"nested": {"a": 1}}, {"items": [1, 2]},
        {"long": "x" * 201}, {"f": 1.5}, {"": "x"}, {f"k{i}": i for i in range(21)},
    ],
)
def test_unsafe_metadata_rejected(bad):
    with pytest.raises(ValueError):
        validate_metadata(bad)


def test_ids_are_allowed_keys():
    assert validate_metadata({"credential_id": "abc", "agent_id": "def"})
