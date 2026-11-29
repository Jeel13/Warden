import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.core.config import ConfigurationError, load_settings
from tests.unit.conftest import TEST_SIGNING_KEY


def b64(pem: bytes) -> str:
    return base64.b64encode(pem).decode()


@pytest.mark.parametrize(
    "value",
    [
        None, "", "CHANGE_ME_base64_pem_ed25519_public_key", "not base64 !!", b64(b"-----BEGIN PUBLIC KEY-----\nxx\n-----END PUBLIC KEY-----\n"),
        b64(ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(  # right format, wrong algorithm
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)),
        b64(TEST_SIGNING_KEY.private_bytes(  # a private key is not accepted where only a public key belongs
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())),
    ],
)
def test_verify_key_must_be_an_ed25519_public_key(set_env, value):
    set_env(MERCHANTHUB_IDENTITY_VERIFY_KEY=value)
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "MERCHANTHUB_IDENTITY_VERIFY_KEY" in str(info.value)
    if value:
        assert value not in str(info.value)


def test_defaults_and_bounds(set_env):
    set_env()
    s = load_settings()
    assert (s.identity_issuer, s.identity_audience, s.delegation_max_ttl_seconds, s.task_default_ttl_seconds) == (
        "merchanthub-demo", "warden", 86400, 900)
    for env in ({"DELEGATION_MAX_TTL_SECONDS": "90000"}, {"TASK_MAX_TTL_SECONDS": "7200"},
                {"TASK_DEFAULT_TTL_SECONDS": "3000", "TASK_MAX_TTL_SECONDS": "1000"}, {"CONSENT_URL_BASE": "ftp://x/"},
                {"CONSENT_URL_BASE": "http://x/consent"}, {"IDENTITY_ISSUER": "Bad Issuer"}):
        set_env(**env)
        with pytest.raises(ConfigurationError):
            load_settings()
