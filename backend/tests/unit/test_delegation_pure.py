import base64
import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.delegation.assertions import AssertionInvalid, AssertionVerifier
from app.delegation.scope import Limits, ScopeError, check_narrows, constraint_allows, parse_scope, scope_hash
from tests.unit.conftest import TEST_SIGNING_KEY, TEST_VERIFY_KEY_B64

CS = uuid.uuid4()


# ------------------------------------------------------------------ assertions
@pytest.fixture
def verifier():
    return AssertionVerifier(verify_key_b64=TEST_VERIFY_KEY_B64, issuer="merchanthub-demo", audience="warden")


def claims(**over):
    now = int(time.time())
    c = {"iss": "merchanthub-demo", "aud": "warden", "sub": "customer_001", "iat": now, "exp": now + 60,
         "jti": uuid.uuid4().hex, "purpose": "consent", "cs": str(CS)}
    c.update(over)
    return {k: v for k, v in c.items() if v is not ...}


def sign(c, key=TEST_SIGNING_KEY, alg="EdDSA", headers=None):
    return jwt.encode(c, key, algorithm=alg, headers=headers)


def check(verifier, token, purpose="consent", cs=CS):
    return verifier.verify(token, purpose=purpose, consent_session_id=cs)


def reason(verifier, token, **kw):
    with pytest.raises(AssertionInvalid) as info:
        check(verifier, token, **kw)
    return info.value.reason


def test_a_valid_assertion_is_accepted(verifier):
    identity = check(verifier, sign(claims()))
    assert (identity.issuer, identity.subject) == ("merchanthub-demo", "customer_001") and len(identity.jti) == 32
    manage = check(verifier, sign(claims(purpose="manage", cs=...)), purpose="manage", cs=None)
    assert manage.subject == "customer_001"


def test_signatures_from_other_keys_and_tampering_are_rejected(verifier):
    other = Ed25519PrivateKey.generate()
    assert reason(verifier, sign(claims(), key=other)) == "signature_or_claims"
    token = sign(claims())
    head, payload, sig = token.split(".")
    forged = jwt.utils.base64url_encode(jwt.utils.base64url_decode(payload).replace(b"customer_001", b"customer_002")).decode()
    assert reason(verifier, f"{head}.{forged}.{sig}") == "signature_or_claims"


def test_algorithm_confusion_is_rejected(verifier):
    public_pem = base64.b64decode(TEST_VERIFY_KEY_B64)
    unsigned = jwt.utils.base64url_encode(b'{"alg":"none","typ":"JWT"}').decode() + "." + \
        jwt.utils.base64url_encode(jwt.api_jws.json.dumps(claims()).encode()).decode() + "."
    assert reason(verifier, unsigned) == "algorithm"
    import hashlib
    import hmac
    import json
    header = jwt.utils.base64url_encode(b'{"alg":"HS256","typ":"JWT"}').decode()
    body = jwt.utils.base64url_encode(json.dumps(claims()).encode()).decode()
    mac = hmac.new(public_pem, f"{header}.{body}".encode(), hashlib.sha256).digest()
    assert reason(verifier, f"{header}.{body}.{jwt.utils.base64url_encode(mac).decode()}") == "algorithm"  # HMAC keyed with the public key
    from cryptography.hazmat.primitives.asymmetric import ec
    assert reason(verifier, sign(claims(), key=ec.generate_private_key(ec.SECP256R1()), alg="ES256")) == "algorithm"


@pytest.mark.parametrize(
    "over,expected",
    [
        ({"iss": "evil-issuer"}, "issuer"), ({"aud": "someone-else"}, "audience"), ({"aud": ["warden", "x"]}, None),
        # Times are offsets resolved when the test runs, not at collection (the suite runs for several minutes).
        ({"exp": -120, "iat": -150, "relative": True}, "expired"),
        ({"iat": 300, "exp": 360, "relative": True}, "lifetime"),
        ({"exp": 600, "relative": True}, "lifetime"),
        ({"jti": ...}, "signature_or_claims"), ({"sub": ...}, "signature_or_claims"), ({"exp": ...}, "signature_or_claims"),
        ({"iat": ...}, "signature_or_claims"), ({"iss": ...}, "signature_or_claims"), ({"aud": ...}, "signature_or_claims"),
        ({"sub": "Customer 1"}, "subject_or_jti"), ({"sub": "../x"}, "subject_or_jti"), ({"jti": "short"}, "subject_or_jti"),
        ({"purpose": "manage"}, "purpose"), ({"purpose": ...}, "purpose"),
        ({"cs": str(uuid.uuid4())}, "consent_binding"), ({"cs": ...}, "consent_binding"),
    ],
)
def test_claims_are_validated(verifier, over, expected):
    if over.get("relative"):
        now = int(time.time())
        over = {k: now + v for k, v in over.items() if k != "relative"}
    token = sign(claims(**over))
    if expected is None:
        assert check(verifier, token).subject == "customer_001"
    else:
        assert reason(verifier, token) == expected


def test_a_management_assertion_cannot_carry_a_consent_binding(verifier):
    assert reason(verifier, sign(claims(purpose="manage")), purpose="manage", cs=None) == "consent_binding"


@pytest.mark.parametrize("token", [None, 5, "", "a.b", "x" * 5000, "not.a.jwt"])
def test_garbage_is_rejected(verifier, token):
    with pytest.raises(AssertionInvalid):
        check(verifier, token)


# ------------------------------------------------------------------ scopes
DELEGATION = {"operations": ["orders.read", "orders.tracking", "orders.refund", "products.read"],
              "limits": {"budget_cents": 20000, "max_amount_cents": 20000}}


def test_scope_parsing_and_canonical_hash():
    a = parse_scope(DELEGATION)
    b = parse_scope({**DELEGATION, "operations": list(reversed(DELEGATION["operations"]))})
    assert a == b and a.operations == tuple(sorted(DELEGATION["operations"]))
    h = scope_hash(a, agent_id="a", service_id="s", ttl_seconds=3600)
    assert h == scope_hash(b, agent_id="a", service_id="s", ttl_seconds=3600) and len(h) == 64
    assert h != scope_hash(a, agent_id="other", service_id="s", ttl_seconds=3600)
    assert h != scope_hash(a, agent_id="a", service_id="s", ttl_seconds=3601)
    assert h != scope_hash(parse_scope({**DELEGATION, "limits": {"budget_cents": 20001}}), agent_id="a", service_id="s", ttl_seconds=3600)


@pytest.mark.parametrize(
    "raw",
    [
        None, [], {}, {"operations": []}, {"operations": ["orders.read", "orders.read"]}, {"operations": ["Orders.Read"]},
        {"operations": ["*"]}, {"operations": ["orders.read"], "extra": 1},
        {"operations": ["orders.read"], "limits": {"budget_cents": 0}}, {"operations": ["orders.read"], "limits": {"budget_cents": -5}},
        {"operations": ["orders.read"], "limits": {"budget_cents": 1.5}}, {"operations": ["orders.read"], "limits": {"budget_cents": "100"}},
        {"operations": ["orders.read"], "limits": {"budget_cents": True}}, {"operations": ["orders.read"], "limits": {"budget_cents": 10**9}},
        {"operations": ["orders.read"], "limits": {"refund_everything": 1}},
        {"operations": ["orders.read"], "resource_constraints": {"order": []}},
        {"operations": ["orders.read"], "resource_constraints": {"order": ["../x"]}},
        {"operations": ["orders.read"], "resource_constraints": {"order": [1042]}},
        {"operations": ["orders.read"], "resource_constraints": {"Order": ["1"]}},
        {"operations": ["orders.read"], "resource_constraints": {"order": ["1", "1"]}},
        {"operations": ["orders.read"], "resource_constraints": {"order": "1042"}},
    ],
)
def test_invalid_scopes(raw):
    with pytest.raises(ScopeError):
        parse_scope(raw)


def test_constraints():
    c = {"order": ("1042",)}
    assert constraint_allows(c, "order", "1042") and not constraint_allows(c, "order", "1043")
    assert not constraint_allows(c, "order", None)
    assert constraint_allows(c, "customer", "customer_001") and constraint_allows(c, None, None)
    assert constraint_allows({}, "order", "anything")


TASK = {"operations": ["orders.read", "orders.tracking", "orders.refund"], "resource_constraints": {"order": ["1042"]},
        "limits": {"budget_cents": 10000, "max_amount_cents": 10000}}


def test_a_narrower_task_is_accepted():
    check_narrows(parse_scope(DELEGATION), parse_scope(TASK), parent_remaining_budget=20000)
    check_narrows(parse_scope({**DELEGATION, "resource_constraints": {"order": ["1042", "1043"]}}), parse_scope(TASK), parent_remaining_budget=None)


@pytest.mark.parametrize(
    "parent,child,remaining,path",
    [
        (DELEGATION, {**TASK, "operations": ["orders.read", "orders.delete"]}, 20000, "operations"),
        ({**DELEGATION, "resource_constraints": {"order": ["1042"]}}, {**TASK, "resource_constraints": {}}, 20000, "resource_constraints.order"),
        ({**DELEGATION, "resource_constraints": {"order": ["1042"]}}, {**TASK, "resource_constraints": {"order": ["1042", "2045"]}}, 20000, "resource_constraints.order"),
        (DELEGATION, {**TASK, "limits": {"budget_cents": 20001}}, 20000, "limits.budget_cents"),
        (DELEGATION, {**TASK, "limits": {"max_amount_cents": 20001}}, 20000, "limits.max_amount_cents"),
        ({"operations": DELEGATION["operations"]}, {**TASK, "limits": {"budget_cents": 1}}, None, "limits.budget_cents"),  # parent has no budget
        (DELEGATION, TASK, 9999, "limits.budget_cents"),  # more than the parent has left: tasks never replenish
    ],
)
def test_expansions_are_rejected(parent, child, remaining, path):
    with pytest.raises(ScopeError) as info:
        check_narrows(parse_scope(parent), parse_scope(child), parent_remaining_budget=remaining)
    assert info.value.path == path


def test_scope_modules_are_pure():
    import ast
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "app" / "delegation" / "scope.py").read_text()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module]
            assert all(n.split(".")[0] in {"hashlib", "json", "re", "collections", "dataclasses", "typing"} for n in names)
