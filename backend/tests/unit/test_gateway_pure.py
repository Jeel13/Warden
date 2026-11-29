import ast
import uuid
from pathlib import Path

import pytest

from app.gateway.bodyschema import BodyInvalid, validate_body
from app.gateway.contextparse import ContextInvalid, parse_resource_context
from app.gateway.rawpath import GatewayPathError, parse_gateway_path
from app.gateway.reasons import EXPLANATIONS, external_explanation, external_reason, is_early_final
from app.gateway.upstream_headers import (
    InvalidIdempotencyKey, build_upstream_headers, derive_idempotency_key, parse_client_idempotency_key,
)


# ------------------------------------------------------------------ raw path
@pytest.mark.parametrize(
    "raw,expected",
    [
        (b"/gateway/merchanthub/products", ("merchanthub", "/products")),
        (b"/gateway/merchanthub/orders/1042/refund", ("merchanthub", "/orders/1042/refund")),
        (b"/gateway/ab/a_b-c/9", ("ab", "/a_b-c/9")),
    ],
)
def test_valid_gateway_paths(raw, expected):
    assert parse_gateway_path(raw, "") == expected


@pytest.mark.parametrize(
    "raw",
    [
        b"/gateway/merchanthub/orders/%31", b"/gateway/merchanthub/orders%2F1", b"/gateway/merchanthub/orders/%2e%2e",
        b"/gateway/merchanthub/orders/%252e", b"/gateway/merchanthub/%00", b"/gateway/merchanthub/orders/..",
        b"/gateway/merchanthub/orders/../x", b"/gateway/merchanthub/./products", b"/gateway/merchanthub/orders/.",
        b"/gateway/merchanthub//products", b"/gateway/merchanthub/orders//1", b"/gateway//products",
        b"/gateway/merchanthub/orders\\1", b"/gateway/merchanthub/orders;x=1", b"/gateway/merchanthub/orders?x=1",
        b"/gateway/merchanthub/orders#f", b"/gateway/merchanthub/products/", b"/gateway/merchanthub",
        b"/gateway/merchanthub/", b"/gateway/", b"/gateway", b"/gateway/Merchanthub/products", b"/gateway/a/products",
        b"/gateway/merchant_hub/products", b"/gateway/-bad/products", b"/gateway/../products", b"/gateway/%6derchanthub/products",
        b"//gateway/merchanthub/products", b"/Gateway/merchanthub/products", b"gateway/merchanthub/products",
        b"/gateway/merchanthub/pr\xc3\xb6ducts", b"/gateway/merchanthub/pro ducts", b"/gateway/merchanthub/pro\tducts",
        b"/gateway/merchanthub/" + b"a" * 65, b"/gateway/merchanthub/" + b"/".join([b"a"] * 9),
        b"/gateway/merchanthub/" + b"a/" * 300, b"/gateway/merchanthub/orders/1\x00", b"/gateway/merchanthub/orders/1\r\n",
        b"/api/v1/agents", b"/internal/context/orders/1", b"/gateway/merchanthub/internal/context/orders/1/../..",
    ],
)
def test_unsafe_raw_paths_are_rejected(raw):
    with pytest.raises(GatewayPathError):
        parse_gateway_path(raw, "")


@pytest.mark.parametrize("raw", [None, "/gateway/merchanthub/products", bytearray(b"/gateway/merchanthub/products"), 5, [b"/x"]])
def test_missing_or_wrongly_typed_raw_path_fails_closed(raw):
    with pytest.raises(GatewayPathError) as info:
        parse_gateway_path(raw, "")
    assert info.value.reason == "raw_path_unavailable"


@pytest.mark.parametrize("root", ["/app", "/", None, b"", "x"])
def test_a_mount_prefix_is_never_accepted(root):
    with pytest.raises(GatewayPathError):
        parse_gateway_path(b"/gateway/merchanthub/products", root)


# ------------------------------------------------------------------ body schema
REFUND = {"type": "object", "additionalProperties": False, "required": ["amount_cents", "currency"],
          "properties": {"amount_cents": {"type": "integer", "minimum": 1, "maximum": 100000000},
                         "currency": {"type": "string", "enum": ["USD"]}, "reason": {"type": "string", "maxLength": 5},
                         "flag": {"type": "boolean"}}}


def test_valid_bodies():
    assert validate_body(REFUND, {"amount_cents": 2500, "currency": "USD"}) == {"amount_cents": 2500, "currency": "USD"}
    assert validate_body(REFUND, {"amount_cents": 1, "currency": "USD", "reason": "12345", "flag": False})
    assert validate_body(REFUND, {"amount_cents": 100000000, "currency": "USD"})


@pytest.mark.parametrize(
    "body",
    [
        {}, {"amount_cents": 1}, {"currency": "USD"}, {"amount_cents": 0, "currency": "USD"},
        {"amount_cents": 100000001, "currency": "USD"}, {"amount_cents": -1, "currency": "USD"},
        {"amount_cents": 25.0, "currency": "USD"}, {"amount_cents": 25.5, "currency": "USD"},
        {"amount_cents": "2500", "currency": "USD"}, {"amount_cents": True, "currency": "USD"},
        {"amount_cents": None, "currency": "USD"}, {"amount_cents": [1], "currency": "USD"},
        {"amount_cents": 10**13, "currency": "USD"}, {"amount_cents": 1, "currency": "EUR"},
        {"amount_cents": 1, "currency": "usd"}, {"amount_cents": 1, "currency": 5}, {"amount_cents": 1, "currency": None},
        {"amount_cents": 1, "currency": "USD", "reason": "123456"}, {"amount_cents": 1, "currency": "USD", "reason": 5},
        {"amount_cents": 1, "currency": "USD", "flag": 1}, {"amount_cents": 1, "currency": "USD", "flag": "true"},
        {"amount_cents": 1, "currency": "USD", "extra": 1}, {"amount_cents": 1, "currency": "USD", "customer_id": "x"},
        [], "text", 5, None, [{"amount_cents": 1, "currency": "USD"}],
    ],
)
def test_invalid_bodies(body):
    with pytest.raises(BodyInvalid):
        validate_body(REFUND, body)


@pytest.mark.parametrize(
    "schema",
    [
        {**REFUND, "additionalProperties": True}, {**REFUND, "$ref": "x"}, {**REFUND, "type": "array"},
        {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "integer", "pattern": "x"}}},
        {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "number"}}},
        {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "string", "minimum": 1}}},
    ],
)
def test_a_stored_schema_outside_the_subset_fails_closed(schema):
    with pytest.raises(BodyInvalid):
        validate_body(schema, {"a": 1} if "a" in schema.get("properties", {}) else {"amount_cents": 1, "currency": "USD"})


def test_error_paths_name_registered_properties_not_input():
    with pytest.raises(BodyInvalid) as info:
        validate_body(REFUND, {"amount_cents": "SECRET-VALUE", "currency": "USD"})
    assert info.value.path == "amount_cents" and "SECRET" not in str(info.value)
    with pytest.raises(BodyInvalid) as info:
        validate_body(REFUND, {"amount_cents": 1, "currency": "USD", "SECRET-KEY": 1})
    assert "SECRET" not in str(info.value)


# ------------------------------------------------------------------ resource context
def ctx(**over):
    base = {"resource_type": "order", "resource_id": "1042", "owner_id": "customer_001", "status": "delivered",
            "refundable_amount_cents": 12000}
    base.update(over)
    return base


def test_valid_context_maps_owner_and_attributes():
    r = parse_resource_context(ctx(), expected_type="order", expected_id="1042")
    assert (r.type, r.id, r.owner_id) == ("order", "1042", "customer_001")
    assert dict(r.attributes) == {"status": "delivered", "refundable_amount_cents": 12000}
    r = parse_resource_context(ctx(owner_id=None, refundable_amount_cents=None), expected_type="order", expected_id="1042")
    assert r.owner_id is None and dict(r.attributes) == {"status": "delivered"}  # null means absent
    assert parse_resource_context({"resource_type": "order", "resource_id": "1042"}, expected_type="order", expected_id="1042").owner_id is None


@pytest.mark.parametrize(
    "payload",
    [
        None, [], "x", 5, {}, ctx(resource_id="1043"), ctx(resource_id=1042), ctx(resource_id=None), ctx(resource_type="customer"),
        ctx(resource_type=None), {k: v for k, v in ctx().items() if k != "resource_id"},
        {k: v for k, v in ctx().items() if k != "resource_type"}, ctx(owner_id=5), ctx(owner_id=""), ctx(owner_id=["x"]),
        ctx(owner_id="x" * 513), ctx(status=1.5), ctx(status=[1]), ctx(status={"a": 1}), ctx(**{"Bad-Name": 1}), ctx(**{"a" * 33: 1}),
        {**ctx(), **{f"a{i}": i for i in range(21)}}, ctx(status="x" * 513),
    ],
)
def test_invalid_context_is_rejected(payload):
    with pytest.raises(ContextInvalid):
        parse_resource_context(payload, expected_type="order", expected_id="1042")


def test_the_requested_resource_must_be_the_returned_resource():
    with pytest.raises(ContextInvalid):
        parse_resource_context(ctx(resource_id="1043", owner_id="someone-else"), expected_type="order", expected_id="1042")


# ------------------------------------------------------------------ upstream headers
ORG, AGENT, REQ = uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)


def headers(method="POST", body=True, key="wr-x"):
    return build_upstream_headers(service_credential="CRED", organization_id=ORG, agent_id=AGENT, request_id=REQ,
                                  method=method, has_body=body, idempotency_key=key)


def test_headers_are_exactly_the_allowlist():
    h = headers()
    assert set(h) == {"Authorization", "Accept", "Accept-Encoding", "User-Agent", "X-Warden-Agent-Id",
                      "X-Warden-Organization-Id", "X-Warden-Request-Id", "Content-Type", "Idempotency-Key"}
    assert h["Authorization"] == "Bearer CRED" and h["X-Warden-Agent-Id"] == str(AGENT)
    assert "X-Warden-Customer-Id" not in h  # never a customer identity for independent agents
    assert set(headers("GET", body=False)) == {"Authorization", "Accept", "Accept-Encoding", "User-Agent",
                                               "X-Warden-Agent-Id", "X-Warden-Organization-Id", "X-Warden-Request-Id"}
    assert "Idempotency-Key" not in headers("GET", True)


def test_idempotency_keys_are_stable_namespaced_and_hub_compatible():
    import re
    other = uuid.UUID(int=9)
    a = derive_idempotency_key(ORG, AGENT, "client-key-0000001", REQ)
    assert a == derive_idempotency_key(ORG, AGENT, "client-key-0000001", uuid.uuid4())  # a retry maps to the same upstream key
    assert a != derive_idempotency_key(ORG, other, "client-key-0000001", REQ)          # another agent cannot collide
    assert a != derive_idempotency_key(other, AGENT, "client-key-0000001", REQ)
    assert derive_idempotency_key(ORG, AGENT, None, REQ) == "wr-" + REQ.hex
    for key in (a, derive_idempotency_key(ORG, AGENT, None, REQ)):
        assert re.fullmatch(r"[A-Za-z0-9_-]{16,64}", key)


@pytest.mark.parametrize("values", [["short"], ["k" * 65], ["has space 000000000"], ["a" * 16, "b" * 16], [""], ["bad/slash/000000000"]])
def test_client_idempotency_keys_are_validated(values):
    with pytest.raises(InvalidIdempotencyKey):
        parse_client_idempotency_key(values)


def test_valid_or_absent_client_idempotency_key():
    assert parse_client_idempotency_key([]) is None
    assert parse_client_idempotency_key(["valid-key-0123456789"]) == "valid-key-0123456789"


# ------------------------------------------------------------------ reasons
def test_early_final_reasons_are_exactly_the_resource_independent_ones():
    final = ["invalid_context", "no_applicable_policy", "boundary_missing", "boundary_organization", "boundary_agent_scope",
             "boundary_customer_entitlement", "delegation_required", "delegation_scope", "task_required", "task_scope"]
    assert all(is_early_final(r) for r in final)
    for r in ("explicit_deny", "no_matching_allow", "evaluation_error", "allowed", "review_required", "resource_unavailable",
              "context_unavailable", "policy_unavailable"):
        assert not is_early_final(r)


def test_a_missing_resource_looks_like_an_unauthorized_one():
    assert external_reason("resource_unavailable") == "no_matching_allow"
    assert external_explanation("resource_unavailable") == external_explanation("no_matching_allow")
    assert external_reason("explicit_deny") == "explicit_deny"
    assert all(code in EXPLANATIONS for code in ("policy_unavailable", "context_unavailable", "context_invalid", "resource_unavailable", "destination_not_allowed"))


# ------------------------------------------------------------------ purity
GATEWAY_PURE = ["rawpath", "bodyschema", "contextparse", "upstream_headers", "reasons"]
ALLOWED = {"__future__", "collections", "dataclasses", "enum", "hashlib", "re", "typing", "uuid"}
PURE_INTERNAL = {"app.services.paths", "app.policies.context", "app.policies.evaluator", "app.policies.domain", "app.policies.fields"}
ROOT = Path(__file__).resolve().parents[2] / "app" / "gateway"


@pytest.mark.parametrize("module", GATEWAY_PURE)
def test_gateway_pure_modules_have_no_infrastructure_imports(module):
    tree = ast.parse((ROOT / f"{module}.py").read_text())
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        for name in names:
            assert name in PURE_INTERNAL or name.split(".")[0] in ALLOWED, f"{module} imports {name}"
        assert not isinstance(node, (ast.Await, ast.AsyncFunctionDef)), module
