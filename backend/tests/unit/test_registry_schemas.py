import copy

import pytest
from pydantic import ValidationError

from app.services.schemas import (
    EndpointCreate, EndpointUpdate, RequestSchema, ServiceCreate, ServiceUpdate,
)

AUTH = {"type": "bearer", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL"}
CTX = {"resource_type": "order", "id_param": "order_id", "context_path": "/internal/context/orders/{order_id}"}


def service(**over):
    return ServiceCreate(**{"name": "S", "slug": "merchanthub", "upstream_base_url": "http://x:1", "auth_config": AUTH, **over})


def endpoint(**over):
    return EndpointCreate(**{"operation_id": "orders.read", "method": "GET", "path_template": "/orders/{order_id}",
                             "risk_level": "low", **over})


def test_valid_inputs():
    assert service().timeout_ms == 5000
    assert endpoint(resource_context=CTX).resource_context.id_param == "order_id"


@pytest.mark.parametrize("slug", ["", "A", "a", "1abc", "has_underscore", "-x", "x" * 64, "a b"])
def test_bad_slugs(slug):
    with pytest.raises(ValidationError):
        service(slug=slug)


@pytest.mark.parametrize(
    "auth",
    [
        {"type": "bearer", "secret_ref": "env:POSTGRES_PASSWORD"},
        {"type": "bearer", "secret_ref": "env:merchanthub_service_credential"},
        {"type": "bearer", "secret_ref": "literal-secret-value"},
        {"type": "bearer", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL", "token": "plaintext"},
        {"type": "basic", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL"},
        {"type": "bearer"},
        {"type": "bearer", "value": "plaintext-secret"},
    ],
)
def test_auth_config_must_be_an_allowed_reference(auth):
    with pytest.raises(ValidationError):
        service(auth_config=auth)


def test_immutable_service_fields_cannot_be_updated():
    with pytest.raises(ValidationError):
        service(organization_id="00000000-0000-0000-0000-000000000000")
    for immutable in ("slug", "upstream_base_url", "auth_config", "organization_id"):
        with pytest.raises(ValidationError):
            ServiceUpdate(**{immutable: "x"})


def test_immutable_endpoint_fields_cannot_be_updated():
    for immutable in ("method", "path_template", "operation_id", "service_id", "organization_id"):
        with pytest.raises(ValidationError):
            EndpointUpdate(**{immutable: "x"})


@pytest.mark.parametrize("op", ["orders", "Orders.read", "orders.", ".read", "orders..read", "orders.read!", "1a.b"])
def test_bad_operation_ids(op):
    with pytest.raises(ValidationError):
        endpoint(operation_id=op)


@pytest.mark.parametrize("tmpl", ["/orders/*", "/orders/{id:int}", "/orders/(.*)", "orders", "/orders/"])
def test_bad_templates(tmpl):
    with pytest.raises(ValidationError):
        endpoint(path_template=tmpl)


def test_resource_context_must_use_endpoint_parameters():
    for bad in (
        {**CTX, "id_param": "other"},
        {**CTX, "context_path": "/internal/{unknown}"},
        {**CTX, "context_path": "/internal/x"},
        {**CTX, "context_path": "http://evil.example/{order_id}"},
        {**CTX, "context_path": "/a/../{order_id}"},
        {**CTX, "extra": 1},
    ):
        with pytest.raises(ValidationError):
            endpoint(resource_context=bad)


GOOD_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["amount_cents", "currency"],
    "properties": {
        "amount_cents": {"type": "integer", "minimum": 1, "maximum": 100000000},
        "currency": {"type": "string", "enum": ["USD"]},
        "reason": {"type": "string", "maxLength": 200},
        "flag": {"type": "boolean"},
    },
}


def test_request_schema_subset_accepted_and_roundtrips():
    stored = RequestSchema(**GOOD_SCHEMA).to_stored()
    assert stored["properties"]["amount_cents"] == {"type": "integer", "minimum": 1, "maximum": 100000000}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s.update(additionalProperties=True),
        lambda s: s.pop("additionalProperties"),
        lambda s: s.update(type="array"),
        lambda s: s.update(required=["missing"]),
        lambda s: s.update(required=["currency", "currency"]),
        lambda s: s.update({"$ref": "http://evil/schema"}),
        lambda s: s.update(oneOf=[]),
        lambda s: s["properties"].update(x={"type": "object"}),
        lambda s: s["properties"].update(x={"type": "array", "items": {"type": "string"}}),
        lambda s: s["properties"].update(x={"type": "string", "pattern": "(a+)+$"}),
        lambda s: s["properties"].update(x={"type": "string", "format": "email"}),
        lambda s: s["properties"].update(x={"type": "integer", "minimum": 5, "maximum": 1}),
        lambda s: s["properties"].update(x={"type": "integer", "minimum": True}),
        lambda s: s["properties"].update(x={"type": "number"}),
        lambda s: s["properties"].update({"Bad-Name": {"type": "boolean"}}),
        lambda s: s["properties"].update(x={"type": "string", "enum": []}),
    ],
)
def test_unsupported_request_schema_constructs_rejected(mutate):
    schema = copy.deepcopy(GOOD_SCHEMA)
    mutate(schema)
    with pytest.raises(ValidationError):
        RequestSchema(**schema)


def test_request_schema_size_limit():
    big = {"type": "object", "additionalProperties": False, "required": [],
           "properties": {f"p{i}": {"type": "string", "enum": [f"{j}" * 60 for j in range(20)]} for i in range(20)}}
    with pytest.raises(ValidationError):
        RequestSchema(**big)
