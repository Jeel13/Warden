import random
import uuid

import pytest

from app.services.paths import (
    InvalidPath, InvalidTemplate, parse_template, render_template, route_signature,
    templates_overlap, validate_request_path,
)
from app.services.resolver import EndpointDefinition, ResolutionError, resolve


def overlap(a, b):
    return templates_overlap(parse_template(a), parse_template(b))


@pytest.mark.parametrize("template", ["/orders", "/orders/{order_id}", "/orders/{order_id}/refund", "/a-b/c_d/{x1}"])
def test_valid_templates(template):
    assert parse_template(template)


@pytest.mark.parametrize(
    "template",
    [
        "", "orders", "/", "/orders/", "//orders", "/orders//x", "/orders/{id", "/orders/id}", "/orders/{Id}",
        "/orders/{1x}", "/orders/{}", "/orders/{a}/{a}", "/orders/*", "/orders/**", "/orders/{id:int}",
        "/orders/(.*)", "/orders/[0-9]+", "/orders/.", "/orders/..", "/orders/a.b", "/orders/{a}x", "/orders/x{a}",
        "/o%20", "/a?b", "/a#b", "/é", "/" + "/".join(["a"] * 9), "/" + "a" * 201,
    ],
)
def test_invalid_templates(template):
    with pytest.raises(InvalidTemplate):
        parse_template(template)


def test_signature_ignores_parameter_names():
    a = route_signature("GET", parse_template("/orders/{order_id}"))
    b = route_signature("GET", parse_template("/orders/{id}"))
    assert a == b == "GET /orders/{}"


@pytest.mark.parametrize(
    "a,b,expected",
    [
        ("/orders/{id}", "/orders/{order_id}", True),
        ("/orders/{id}", "/orders/export", True),
        ("/orders/export", "/orders/export", True),
        ("/orders/export", "/orders/import", False),
        ("/orders/{id}", "/orders/{id}/refund", False),
        ("/{a}/{b}", "/x/{c}", True),
        ("/{a}/refund", "/orders/{c}", True),
        ("/a/{x}/c", "/a/{y}/d", False),
    ],
)
def test_overlap(a, b, expected):
    assert overlap(a, b) is expected and overlap(b, a) is expected


@pytest.mark.parametrize(
    "path",
    [
        "", "/", "orders", "/orders/", "//orders", "/orders//1", "/orders/%32", "/orders/%2e%2e", "/orders/%2F1",
        "/orders/%00", "/orders/..", "/orders/.", "/orders/../x", "/./orders", "/orders\\1", "/orders;x=1",
        "/orders?x=1", "/orders#f", "/orders/1\n", "/orders/ 1", "/orders/é", "/orders/\x00", "/orders/1\x7f",
        "/orders/a.b", "/" + "a" * 513, "/" + "a" * 65, "/" + "/".join(["a"] * 9), "/orders/%252e",
    ],
)
def test_unsafe_request_paths_rejected(path):
    with pytest.raises(InvalidPath):
        validate_request_path(path)


def ep(op, method, template, enabled=True):
    return EndpointDefinition(uuid.uuid4(), uuid.UUID(int=1), op, method, template, enabled, "low")


ENDPOINTS = [
    ep("orders.read", "GET", "/orders/{order_id}"),
    ep("orders.refund", "POST", "/orders/{order_id}/refund"),
    ep("orders.delete", "DELETE", "/orders/{order_id}", enabled=False),
    ep("products.read", "GET", "/products"),
]


def code_of(method, path, endpoints=ENDPOINTS):
    with pytest.raises(ResolutionError) as info:
        resolve(endpoints, method, path)
    return info.value.code


def test_resolution_extracts_parameters_and_fields():
    resolved = resolve(ENDPOINTS, "POST", "/orders/1042/refund")
    assert resolved.operation_id == "orders.refund"
    assert resolved.path_params == {"order_id": "1042"}
    assert resolved.risk_level == "low"
    assert resolve(ENDPOINTS, "GET", "/products").path_params == {}


def test_rejections_have_distinct_codes():
    assert code_of("GET", "/nothing") == "operation_not_found"
    assert code_of("GET", "/orders/1/refund") == "method_not_allowed"
    assert code_of("PUT", "/orders/1") == "method_not_allowed"
    assert code_of("DELETE", "/orders/1") == "endpoint_disabled"
    assert code_of("TRACE", "/products") == "invalid_method"
    assert code_of("get", "/products") == "invalid_method"
    assert code_of("GET", "/orders/%31") == "invalid_path"
    assert code_of("GET", "/orders/..") == "invalid_path"


def test_disabled_endpoint_does_not_fall_through():
    # A disabled endpoint must never be served by a different registered route.
    assert code_of("DELETE", "/orders/1042") == "endpoint_disabled"


def test_ambiguous_registry_fails_closed():
    broken = [ep("a.read", "GET", "/orders/{id}"), ep("b.read", "GET", "/orders/export")]
    assert code_of("GET", "/orders/export", broken) == "ambiguous_route"
    assert resolve(broken, "GET", "/orders/5").operation_id == "a.read"  # only one match


def test_result_independent_of_endpoint_order():
    reference = resolve(ENDPOINTS, "GET", "/orders/7")
    rng = random.Random(1)
    for _ in range(20):
        shuffled = ENDPOINTS[:]
        rng.shuffle(shuffled)
        assert resolve(shuffled, "GET", "/orders/7") == reference


def test_resolution_is_case_sensitive():
    assert code_of("GET", "/Products") == "operation_not_found"


def test_render_template():
    assert render_template("/internal/context/orders/{order_id}", {"order_id": "1042"}) == "/internal/context/orders/1042"
    for bad in ({}, {"order_id": "1", "x": "2"}, {"order_id": "../x"}, {"order_id": "a/b"}, {"order_id": ""},
                {"order_id": "%2e"}, {"order_id": "a" * 65}, {"order_id": 5}):
        with pytest.raises(InvalidPath):
            render_template("/internal/context/orders/{order_id}", bad)
