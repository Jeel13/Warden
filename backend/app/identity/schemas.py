import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.identity.enums import AgentType


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(Strict):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class AdminInfo(BaseModel):
    id: uuid.UUID
    username: str


class OrganizationInfo(BaseModel):
    id: uuid.UUID
    slug: str
    name: str


class SessionInfo(BaseModel):
    administrator: AdminInfo
    organization: OrganizationInfo
    csrf_token: str
    expires_at: datetime | None = None


class AgentCreate(Strict):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    agent_type: AgentType


class AgentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    description: str | None
    agent_type: str
    status: str
    created_at: datetime
    updated_at: datetime


class CredentialCreate(Strict):
    label: str | None = Field(default=None, min_length=1, max_length=64)
    ttl_seconds: int | None = Field(default=None, strict=True)


class CredentialRead(BaseModel):
    """Safe metadata only. The token and its hash are never part of this model."""

    id: uuid.UUID
    agent_id: uuid.UUID
    label: str | None
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    status: Literal["active", "expired", "revoked"]
    purpose: Literal["independent", "bootstrap", "delegated", "task"]


class CredentialIssued(CredentialRead):
    token: str
