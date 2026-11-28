"""Validated input and output schemas for the registry. All input models forbid unknown fields."""

import json
import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from app.services.enums import HttpMethod, RiskLevel
from app.services.paths import InvalidTemplate, param_names, parse_template

# Only this reference may appear in auth_config, so a registry record can never make the
# gateway read an arbitrary environment variable.
ALLOWED_SECRET_REFS = ("env:MERCHANTHUB_SERVICE_CREDENTIAL",)
MAX_REQUEST_SCHEMA_BYTES = 8192

SLUG = r"^[a-z][a-z0-9-]{1,62}$"
OPERATION_ID = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"
_PROPERTY_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class BearerAuthConfig(Strict):
    type: Literal["bearer"]
    secret_ref: str

    @field_validator("secret_ref")
    @classmethod
    def _allowed(cls, value: str) -> str:
        if value not in ALLOWED_SECRET_REFS:
            raise ValueError("secret_ref is not an allowed reference")
        return value


class ResourceContext(Strict):
    resource_type: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    id_param: str
    context_path: str

    @model_validator(mode="after")
    def _templates(self) -> "ResourceContext":
        try:
            names = param_names(parse_template(self.context_path))
        except InvalidTemplate:
            raise ValueError("context_path is not a valid template") from None
        if self.id_param not in names:
            raise ValueError("context_path must contain id_param")
        return self


# ---- minimal request schema subset. Anything else is rejected, never ignored. ----
class IntegerProperty(Strict):
    type: Literal["integer"]
    minimum: StrictInt | None = None
    maximum: StrictInt | None = None

    @model_validator(mode="after")
    def _range(self) -> "IntegerProperty":
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum exceeds maximum")
        return self


class StringProperty(Strict):
    type: Literal["string"]
    maxLength: int | None = Field(default=None, ge=1, le=1000)
    enum: list[Annotated[str, Field(min_length=1, max_length=64)]] | None = Field(default=None, min_length=1, max_length=20)


class BooleanProperty(Strict):
    type: Literal["boolean"]


Property = Annotated[Union[IntegerProperty, StringProperty, BooleanProperty], Field(discriminator="type")]


class RequestSchema(Strict):
    type: Literal["object"]
    additionalProperties: Literal[False]
    required: list[str] = Field(default_factory=list, max_length=20)
    properties: dict[str, Property] = Field(max_length=20)

    @model_validator(mode="after")
    def _consistent(self) -> "RequestSchema":
        if not all(_PROPERTY_NAME.fullmatch(name) for name in self.properties):
            raise ValueError("invalid property name")
        if len(set(self.required)) != len(self.required) or not set(self.required) <= set(self.properties):
            raise ValueError("required must list distinct declared properties")
        if len(json.dumps(self.model_dump(exclude_none=True))) > MAX_REQUEST_SCHEMA_BYTES:
            raise ValueError("request schema too large")
        return self

    def to_stored(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class ServiceCreate(Strict):
    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(pattern=SLUG)
    upstream_base_url: str = Field(min_length=1, max_length=255)
    auth_config: BearerAuthConfig
    timeout_ms: int = Field(default=5000, ge=100, le=10000)


class ServiceUpdate(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    enabled: bool | None = None
    timeout_ms: int | None = Field(default=None, ge=100, le=10000)


class EndpointCreate(Strict):
    operation_id: str = Field(pattern=OPERATION_ID, max_length=100)
    method: HttpMethod
    path_template: str
    risk_level: RiskLevel
    resource_context: ResourceContext | None = None
    request_schema: RequestSchema | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "EndpointCreate":
        validate_context_against_template(self.resource_context, self.path_template)
        return self


class EndpointUpdate(Strict):
    enabled: bool | None = None
    risk_level: RiskLevel | None = None
    resource_context: ResourceContext | None = None
    request_schema: RequestSchema | None = None


def validate_context_against_template(context: ResourceContext | None, path_template: str) -> None:
    try:
        endpoint_params = set(param_names(parse_template(path_template)))
    except InvalidTemplate:
        raise ValueError("path_template is not a valid template") from None
    if context is None:
        return
    context_params = set(param_names(parse_template(context.context_path)))
    if context.id_param not in endpoint_params or not context_params <= endpoint_params:
        raise ValueError("resource_context parameters must come from the endpoint path_template")


class ServiceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    slug: str
    upstream_base_url: str
    auth_config: dict[str, Any]
    enabled: bool
    timeout_ms: int
    created_at: datetime
    updated_at: datetime


class EndpointRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    service_id: uuid.UUID
    operation_id: str
    method: str
    path_template: str
    resource_context: dict[str, Any] | None
    request_schema: dict[str, Any] | None
    risk_level: str
    enabled: bool
    created_at: datetime
    updated_at: datetime
