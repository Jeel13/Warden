import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DelegationRequestCreate(Strict):
    service_slug: str = Field(pattern=r"^[a-z][a-z0-9-]{1,62}$")
    operations: Any
    resource_constraints: Any = None
    limits: Any = None
    ttl_seconds: StrictInt


class CodeExchange(Strict):
    code: str = Field(min_length=1, max_length=100)


class CustomerLogin(Strict):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    consent_session_id: uuid.UUID | None = None
    organization_slug: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{1,62}$")


class ConsentDecision(Strict):
    scope_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class TaskCreate(Strict):
    operations: Any
    resource_constraints: Any = None
    limits: Any = None
    max_budget_operations: StrictInt = Field(default=0, ge=0, le=100)
    ttl_seconds: StrictInt | None = None


class DelegationRead(BaseModel):
    id: uuid.UUID
    agent_id: uuid.UUID
    service_id: uuid.UUID
    subject: str
    operations: list[str]
    resource_constraints: dict[str, list[str]]
    budget_cents: int | None
    budget_used_cents: int
    max_amount_cents: int | None
    status: str
    expires_at: datetime
    created_at: datetime
    revoked_at: datetime | None
    revoked_by: str | None


class TaskRead(BaseModel):
    id: uuid.UUID
    delegation_id: uuid.UUID
    agent_id: uuid.UUID
    operations: list[str]
    resource_constraints: dict[str, list[str]]
    budget_cents: int | None
    budget_used_cents: int
    max_amount_cents: int | None
    max_budget_operations: int
    budget_operations_used: int
    status: str
    expires_at: datetime
    created_at: datetime
    completed_at: datetime | None
    revoked_at: datetime | None
