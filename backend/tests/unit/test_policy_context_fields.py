import pytest

from app.policies.context import (
    Action, Applicability, AuthorizationContext, BoundaryKind, DelegationContext, HardBoundary, Principal,
    RequestData, Resource, TaskContext, validate_context,
)
from app.policies.fields import MISSING, field_spec, lookup
from app.policies.strictjson import StrictJsonError, loads_strict

NA = Applicability.NOT_APPLICABLE
REQ = Applicability.REQUIRED
BOUNDS = (HardBoundary(BoundaryKind.ORGANIZATION, True), HardBoundary(BoundaryKind.AGENT_SCOPE, True))


def ctx(**over) -> AuthorizationContext:
    base = dict(
        principal=Principal("org1", "agent1", "cred1", "independent"),
        action=Action("svc1", "ep1", "products.read", "GET"),
        resource=None, request=RequestData({}, {}, None), boundaries=BOUNDS,
        delegation=DelegationContext(NA), task=TaskContext(NA),
    )
    base.update(over)
    return AuthorizationContext(**base)


def delegated(**over) -> AuthorizationContext:
    base = dict(
        principal=Principal("org1", "agent1", "cred1", "delegated", "user1"),
        delegation=DelegationContext(REQ, True, "user1", True),
        boundaries=BOUNDS + (HardBoundary(BoundaryKind.CUSTOMER_ENTITLEMENT, True),),
    )
    base.update(over)
    return ctx(**base)


def test_valid_contexts():
    assert validate_context(ctx()) is None
    assert validate_context(delegated()) is None
    assert validate_context(ctx(resource=Resource("order", "1042", "u1", {"status": "delivered", "n": 5, "f": True}),
                                request=RequestData({"order_id": "1042"}, {"q": 1}, {"amount_cents": 25}))) is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda: ctx(principal=Principal("", "a", "c", "independent")),
        lambda: ctx(principal=Principal("o", "a", "c", "robot")),
        lambda: ctx(principal=Principal("o", "a", "c", "independent", "user1")),  # independent with a user
        lambda: ctx(action=Action("s", "e", "op", "TRACE")),
        lambda: ctx(action=Action("s", "e", "", "GET")),
        lambda: ctx(resource=Resource("order", "1", "u", {"x": 1.5})),            # float
        lambda: ctx(resource=Resource("order", "1", "u", {"x": None})),           # null
        lambda: ctx(resource=Resource("order", "1", "u", {"BadName": 1})),
        lambda: ctx(request=RequestData({"id": 5}, {}, None)),                    # non-string path value
        lambda: ctx(request=RequestData({}, {"q": [1]}, None)),
        lambda: ctx(request=RequestData({}, {}, {"amount": 2.0})),
        lambda: ctx(boundaries=BOUNDS + (HardBoundary(BoundaryKind.ORGANIZATION, True),)),   # duplicate kind
        lambda: ctx(boundaries=(HardBoundary(BoundaryKind.ORGANIZATION, 1),)),               # not a bool
        lambda: ctx(delegation=DelegationContext(NA, True, "u", True)),                       # populated but not applicable
        lambda: ctx(delegation=DelegationContext(REQ, True, "u", True)),                      # independent requiring delegation
        lambda: delegated(delegation=DelegationContext(NA)),                                  # delegated without delegation
        lambda: ctx(task=TaskContext(NA, True, "t", True)),
        lambda: ctx(task=TaskContext(REQ, 1, "t", True)),
        lambda: "not a context",
    ],
)
def test_invalid_contexts_are_reported(mutate):
    assert validate_context(mutate()) is not None


def test_context_models_are_immutable_and_require_boundary_inputs():
    c = ctx()
    with pytest.raises(Exception):
        c.principal = None  # type: ignore[misc]
    with pytest.raises(TypeError):
        AuthorizationContext(principal=c.principal, action=c.action, resource=None, request=c.request,
                             boundaries=BOUNDS)  # delegation and task cannot be omitted


@pytest.mark.parametrize(
    "path,trusted",
    [
        ("principal.agent_id", True), ("principal.delegated_user_id", True), ("action.operation_id", True),
        ("resource.owner_id", True), ("resource.attributes.status", True), ("request.path.order_id", False),
        ("request.query.limit", False), ("request.body.amount_cents", False),
    ],
)
def test_catalogue_fields(path, trusted):
    spec = field_spec(path)
    assert spec is not None and spec.trusted is trusted


@pytest.mark.parametrize(
    "path",
    ["", "principal", "principal.credential_id", "principal.password", "resource.attributes", "resource.attributes.A",
     "request.body.a.b", "request.body.", "request.headers.authorization", "env.HOME", "__class__", "request.body.1x",
     "resource.attributes.a-b", "request.cookies.x", 5, None, "principal.agent_id.x"],
)
def test_fields_outside_the_catalogue_are_unknown(path):
    assert field_spec(path) is None


def test_lookup_returns_values_and_missing():
    c = ctx(resource=Resource("order", "1042", None, {"status": "delivered"}),
            request=RequestData({"order_id": "1042"}, {}, {"amount_cents": 0, "flag": False}))
    get = lambda p: lookup(c, field_spec(p))  # noqa: E731
    assert get("principal.agent_id") == "agent1" and get("action.method") == "GET"
    assert get("resource.id") == "1042" and get("resource.attributes.status") == "delivered"
    assert get("resource.owner_id") is MISSING                       # absent owner is missing, not None
    assert get("resource.attributes.other") is MISSING
    assert get("request.path.order_id") == "1042"
    assert get("request.body.amount_cents") == 0 and get("request.body.flag") is False  # falsy values are present
    assert get("request.query.x") is MISSING and get("principal.delegated_user_id") is MISSING
    assert lookup(ctx(), field_spec("resource.id")) is MISSING        # no resource at all


@pytest.mark.parametrize(
    "raw",
    [b'{"a": 1, "a": 2}', b'{"x": {"a": 1, "a": 2}}', b'[{"a": 1, "a": 1}]', b'{"a": NaN}', b'{"a": Infinity}',
     b"\xff\xfe", b"{", b"", b"[" * 13 + b"]" * 13, b" " * (64 * 1024 + 1)],
)
def test_strict_json_rejections(raw):
    with pytest.raises(StrictJsonError):
        loads_strict(raw)


def test_strict_json_accepts_normal_documents():
    assert loads_strict(b'{"a": [1, {"b": "x"}], "c": true}') == {"a": [1, {"b": "x"}], "c": True}
    assert loads_strict(b"[" * 12 + b"]" * 12)
