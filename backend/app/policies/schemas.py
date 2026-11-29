import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PolicyCreate(Strict):
    service_id: uuid.UUID
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    target: Any  # validated by the pure definition parser
    rules: Any


class PolicyUpdate(Strict):
    expected_version: StrictInt = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    target: Any = None
    rules: Any = None


class VersionBody(Strict):
    expected_version: StrictInt = Field(ge=1)


class PolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    service_id: uuid.UUID
    name: str
    description: str | None
    version: int
    enabled: bool
    target: dict[str, Any]
    rules: list[dict[str, Any]]
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
