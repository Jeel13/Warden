"""Demonstration agents and policies for the MerchantHub demo.

Idempotent and non-destructive: missing records are created, existing ones are never modified, and
differences are reported as drift. No credentials, delegations, tasks or customers are created."""

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import AuditContext
from app.identity.agents import AgentService
from app.identity.models import Agent
from app.identity.schemas import AgentCreate
from app.policies.definition import canonical, parse_definition
from app.policies.models import PolicyRow
from app.policies.service import PolicyService
from app.services.models import Service

SERVICE_SLUG = "merchanthub"
INVENTORY_SCOUT = ("Inventory Scout", "independent")
SHOPPING_ASSISTANT = ("Shopping Assistant", "delegated")
REVIEW_THRESHOLD_CENTS = 5000

ALLOW_ALWAYS = {"id": "allow-always", "effect": "allow", "conditions": []}
OWNED = {"field": "resource.owner_id", "op": "eq", "value_from": "principal.delegated_user_id"}

# (name, description, agent, operations, rules)
DEMO_POLICIES = [
    ("inventory-scout-read", "Inventory Scout may read the catalogue and inventory.", INVENTORY_SCOUT,
     ["products.read", "inventory.read"], [ALLOW_ALWAYS]),
    ("shopping-assistant-catalog", "Shopping Assistant may read the catalogue.", SHOPPING_ASSISTANT,
     ["products.read"], [ALLOW_ALWAYS]),
    ("shopping-assistant-orders-read", "Shopping Assistant may read the customer's own orders and tracking.",
     SHOPPING_ASSISTANT, ["orders.read", "orders.tracking"],
     [{"id": "owned-order", "effect": "allow", "conditions": [OWNED]}]),
    ("shopping-assistant-refund", "Refunds on the customer's own orders; large refunds need review.",
     SHOPPING_ASSISTANT, ["orders.refund"],
     [{"id": "owned-order", "effect": "allow", "conditions": [OWNED]},
      {"id": "large-refund-review", "effect": "review",
       "conditions": [{"field": "request.body.amount_cents", "op": "gt", "value": REVIEW_THRESHOLD_CENTS}]}]),
    ("shopping-assistant-delete-deny", "Shopping Assistant may never delete orders.", SHOPPING_ASSISTANT,
     ["orders.delete"], [{"id": "never-delete", "effect": "deny", "conditions": []}]),
]


@dataclass
class DemoReport:
    created: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    drift: list[str] = field(default_factory=list)


async def seed_demo_policies(
    session: AsyncSession, organization_id: uuid.UUID, *, default_ttl_seconds: int, max_ttl_seconds: int
) -> DemoReport:
    report = DemoReport()
    system = AuditContext("system")
    service_id = await session.scalar(
        select(Service.id).where(Service.organization_id == organization_id, Service.slug == SERVICE_SLUG))
    if service_id is None:
        report.drift.append(f"service {SERVICE_SLUG} is missing (seed the registry first)")
        return report

    agents = AgentService(session, organization_id, default_ttl_seconds=default_ttl_seconds, max_ttl_seconds=max_ttl_seconds)
    agent_ids: dict[str, uuid.UUID] = {}
    for name, agent_type in (INVENTORY_SCOUT, SHOPPING_ASSISTANT):
        row = await session.scalar(select(Agent).where(Agent.organization_id == organization_id, Agent.name == name))
        if row is None:
            row = await agents.create(AgentCreate(name=name, agent_type=agent_type), system)
            report.created.append(f"agent {name}")
        elif row.agent_type != agent_type or row.status != "active":
            report.drift.append(f"agent {name}")
        else:
            report.unchanged.append(f"agent {name}")
        agent_ids[name] = row.id

    policies = PolicyService(session, organization_id)
    for name, description, (agent_name, agent_type), operations, rules in DEMO_POLICIES:
        target = {"agent_ids": [str(agent_ids[agent_name])], "operation_ids": operations, "agent_type": agent_type}
        existing = await session.scalar(select(PolicyRow).where(
            PolicyRow.organization_id == organization_id, PolicyRow.service_id == service_id, PolicyRow.name == name))
        if existing is None:
            await policies.create(service_id=service_id, name=name, description=description, target=target,
                                  rules=rules, ctx=system, created_by=None)
            report.created.append(f"policy {name}")
            continue
        parsed_target, parsed_rules = parse_definition(target, rules)
        want_target, want_rules = canonical(parsed_target, parsed_rules)
        # `enabled` is deliberately not compared: an administrator may disable a policy on purpose.
        same = (existing.description, existing.target, existing.rules) == (description, want_target, want_rules)
        (report.unchanged if same else report.drift).append(f"policy {name}")
    return report
