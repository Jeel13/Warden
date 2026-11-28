import pytest

from app.core.config import ConfigurationError, load_settings
from app.core.urls import InvalidOrigin, normalize_origin


@pytest.mark.parametrize(
    "url,expected",
    [
        ("http://merchant-hub:9000", "http://merchant-hub:9000"),
        ("HTTP://Merchant-Hub:9000/", "http://merchant-hub:9000"),
        ("https://example.com:443", "https://example.com"),
        ("http://example.com:80/", "http://example.com"),
    ],
)
def test_valid_origins_are_normalized(url, expected):
    assert normalize_origin(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "", "merchant-hub:9000", "ftp://host", "file:///etc/passwd", "//host",
        "http://user:pw@host", "http://user@host", "http://host/path", "http://host/?q=1",
        "http://host#frag", "http://host:99999", "http://host:abc", "http://ho st",
        "http://host\\evil", "http://host\n", "http://", "javascript:alert(1)", "http://host/%2e",
    ],
)
def test_non_origins_rejected(url):
    with pytest.raises(InvalidOrigin):
        normalize_origin(url)


def test_setting_required_and_validated(set_env):
    set_env(MERCHANTHUB_BASE_URL=None)
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "MERCHANTHUB_BASE_URL" in str(info.value)
    set_env(MERCHANTHUB_BASE_URL="http://user:pw-secret@host")
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "pw-secret" not in str(info.value)
    set_env(MERCHANTHUB_BASE_URL="HTTP://Merchant-Hub:9000/")
    assert load_settings().merchanthub_base_url == "http://merchant-hub:9000"
