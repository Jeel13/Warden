from enum import StrEnum


class AgentType(StrEnum):
    INDEPENDENT = "independent"
    DELEGATED = "delegated"


class AgentStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    REVOKED = "revoked"
