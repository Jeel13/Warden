"""Organization-scoped policy persistence.

Every query filters by `organization_id`. Mutations lock the policy row, check the caller's expected
version (optimistic concurrency), bump `version` once per effective change and write their audit event,
with the full definition, in the caller's transaction. Methods flush but never commit."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditContext, audit
from app.core.errors import ApiError
from app.identity.models import Agent
from app.policies.definition import PolicyDefinitionError, canonical, parse_definition
from app.policies.domain import Policy
from app.policies.endpoint_check import OperationInfo, check_against_operations
from app.policies.models import PolicyRow
from app.services.models import Endpoint, Service
from app.services.paths import param_names, parse_template

MAX_PAGE_SIZE = 100


class _Unset:
    def __repr__(self) -> str:  # pragma: no cover
        return "UNSET"


UNSET: Any = _Unset()


class StoredPolicyInvalid(Exception):
    """A stored policy no longer parses. Callers must fail closed, never skip it."""


def _snapshot(row: PolicyRow) -> dict[str, Any]:
    return {"name": row.name, "description": row.description, "enabled": row.enabled,
            "target": row.target, "rules": row.rules}


def to_domain(row: PolicyRow) -> Policy:
    try:
        target, rules = parse_definition(row.target, row.rules)
    except PolicyDefinitionError as exc:
        raise StoredPolicyInvalid(str(row.id)) from exc
    return Policy(str(row.id), str(row.organization_id), str(row.service_id), row.version, row.enabled, target, rules)


def _body_types(schema: dict[str, Any] | None) -> dict[str, str] | None:
    if not schema:
        return None
    return {name: prop["type"] for name, prop in schema.get("properties", {}).items()}


class PolicyService:
    def __init__(self, session: AsyncSession, organization_id: uuid.UUID) -> None:
        self._s = session
        self._org = organization_id

    # ---------------------------------------------------------------- validation
    async def _validated_definition(self, service_id: uuid.UUID, target_raw: Any, rules_raw: Any):
        try:
            target, rules = parse_definition(target_raw, rules_raw)
        except PolicyDefinitionError as exc:
            raise ApiError("invalid_policy", detail=exc.detail) from None

        if await self._s.scalar(select(Service.id).where(Service.id == service_id, Service.organization_id == self._org)) is None:
            raise ApiError("invalid_reference", detail="service_id: does not reference a service in this organization")

        agent_ids = {uuid.UUID(a) for a in target.agent_ids}
        agents = (await self._s.execute(
            select(Agent.id, Agent.agent_type).where(Agent.organization_id == self._org, Agent.id.in_(agent_ids))
        )).all()
        if len(agents) != len(agent_ids):
            raise ApiError("invalid_reference", detail="target.agent_ids: references an unknown agent")
        if target.agent_type is not None and any(a.agent_type != target.agent_type for a in agents):
            raise ApiError("invalid_policy", detail="target.agent_type: does not match a targeted agent")

        endpoints = (await self._s.scalars(
            select(Endpoint).where(Endpoint.organization_id == self._org, Endpoint.service_id == service_id,
                                   Endpoint.operation_id.in_(target.operation_ids))
        )).all()
        if {e.operation_id for e in endpoints} != set(target.operation_ids):
            raise ApiError("invalid_reference", detail="target.operation_ids: references an unknown operation")
        operations = [
            OperationInfo(e.operation_id, frozenset(param_names(parse_template(e.path_template))),
                          e.resource_context is not None, _body_types(e.request_schema))
            for e in sorted(endpoints, key=lambda e: e.operation_id)
        ]
        try:
            check_against_operations(rules, operations)
        except PolicyDefinitionError as exc:
            raise ApiError("invalid_policy", detail=exc.detail) from None
        return target, rules

    # ---------------------------------------------------------------- reads
    async def get(self, policy_id: uuid.UUID, *, lock: bool = False) -> PolicyRow:
        stmt = select(PolicyRow).where(PolicyRow.id == policy_id, PolicyRow.organization_id == self._org)
        row = await self._s.scalar(stmt.with_for_update() if lock else stmt)
        if row is None:
            raise ApiError("not_found")
        return row

    async def list_policies(self, limit: int = 50, offset: int = 0, service_id: uuid.UUID | None = None) -> list[PolicyRow]:
        if not (1 <= limit <= MAX_PAGE_SIZE) or offset < 0:
            raise ApiError("validation_error")
        stmt = select(PolicyRow).where(PolicyRow.organization_id == self._org)
        if service_id is not None:
            stmt = stmt.where(PolicyRow.service_id == service_id)
        return list((await self._s.scalars(stmt.order_by(PolicyRow.created_at, PolicyRow.id).limit(limit).offset(offset))).all())

    # ---------------------------------------------------------------- writes
    async def create(
        self, *, service_id: uuid.UUID, name: str, description: str | None, target: Any, rules: Any,
        ctx: AuditContext, created_by: uuid.UUID | None = None,
    ) -> PolicyRow:
        parsed_target, parsed_rules = await self._validated_definition(service_id, target, rules)
        t, r = canonical(parsed_target, parsed_rules)
        row = PolicyRow(organization_id=self._org, service_id=service_id, name=name, description=description,
                        version=1, target=t, rules=r, enabled=True, created_by=created_by)
        await self._insert(row)
        await audit.record(
            self._s, ctx, organization_id=self._org, event_type="policy.created", target_type="policy", target_id=row.id,
            metadata={"service_id": str(service_id), "version_to": 1}, details=_snapshot(row),
        )
        return row

    async def update(
        self, policy_id: uuid.UUID, expected_version: int, ctx: AuditContext, *, name: Any = UNSET,
        description: Any = UNSET, target: Any = UNSET, rules: Any = UNSET,
    ) -> PolicyRow:
        row = await self.get(policy_id, lock=True)  # serializes concurrent mutations
        self._check_version(row, expected_version)
        new_name = row.name if name is UNSET else name
        new_description = row.description if description is UNSET else description
        new_target, new_rules = row.target, row.rules
        if target is not UNSET or rules is not UNSET:
            parsed_target, parsed_rules = await self._validated_definition(
                row.service_id, row.target if target is UNSET else target, row.rules if rules is UNSET else rules)
            new_target, new_rules = canonical(parsed_target, parsed_rules)
        if (new_name, new_description, new_target, new_rules) == (row.name, row.description, row.target, row.rules):
            return row  # nothing effective changed: no version bump, no audit event
        previous = row.version
        row.name, row.description, row.target, row.rules = new_name, new_description, new_target, new_rules
        await self._bump(row)
        await audit.record(
            self._s, ctx, organization_id=self._org, event_type="policy.updated", target_type="policy", target_id=row.id,
            metadata={"service_id": str(row.service_id), "version_from": previous, "version_to": row.version},
            details=_snapshot(row),
        )
        return row

    async def set_enabled(self, policy_id: uuid.UUID, enabled: bool, expected_version: int, ctx: AuditContext) -> PolicyRow:
        row = await self.get(policy_id, lock=True)
        self._check_version(row, expected_version)
        if row.enabled is enabled:
            raise ApiError("invalid_transition")
        previous = row.version
        row.enabled = enabled
        await self._bump(row)
        await audit.record(
            self._s, ctx, organization_id=self._org, event_type="policy.enabled" if enabled else "policy.disabled",
            target_type="policy", target_id=row.id,
            metadata={"service_id": str(row.service_id), "version_from": previous, "version_to": row.version},
            details=_snapshot(row),
        )
        return row

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _check_version(row: PolicyRow, expected: int) -> None:
        if type(expected) is not int or row.version != expected:
            raise ApiError("version_conflict")

    async def _bump(self, row: PolicyRow) -> None:
        row.version += 1
        row.updated_at = datetime.now(UTC)
        try:
            async with self._s.begin_nested():
                await self._s.flush()
        except IntegrityError:
            raise ApiError("conflict_name") from None

    async def _insert(self, row: PolicyRow) -> None:
        try:
            async with self._s.begin_nested():
                self._s.add(row)
                await self._s.flush()
        except IntegrityError as exc:
            name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            raise ApiError("conflict_name" if name == "uq_policies_org_service_name" else "validation_error") from None


async def load_policies(
    session: AsyncSession, organization_id: uuid.UUID, service_id: uuid.UUID, agent_id: uuid.UUID
) -> list[Policy]:
    """Enabled policies that name this agent, as pure policy objects.

    Operation and agent-type filtering is left to the evaluator so the loader cannot narrow semantics.
    A stored policy that no longer parses raises StoredPolicyInvalid: the caller must deny."""
    rows = (await session.scalars(
        select(PolicyRow).where(
            PolicyRow.organization_id == organization_id, PolicyRow.service_id == service_id,
            PolicyRow.enabled.is_(True), PolicyRow.target["agent_ids"].contains([str(agent_id)]),
        ).order_by(PolicyRow.id)
    )).all()
    return [to_domain(r) for r in rows]
