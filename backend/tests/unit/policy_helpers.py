"""Builders shared by the evaluator tests."""

import uuid

from app.policies.context import (
    Action, Applicability, AuthorizationContext, BoundaryKind, DelegationContext, HardBoundary, Principal,
    RequestData, Resource, TaskContext,
)
from app.policies.definition import parse_definition
from app.policies.domain import Policy

ORG, SVC = "org-1", "svc-1"
AGENT, OTHER_AGENT = str(uuid.UUID(int=1)), str(uuid.UUID(int=2))
NA, REQ = Applicability.NOT_APPLICABLE, Applicability.REQUIRED
BOUNDS = (HardBoundary(BoundaryKind.ORGANIZATION, True), HardBoundary(BoundaryKind.AGENT_SCOPE, True))
ENTITLEMENT = HardBoundary(BoundaryKind.CUSTOMER_ENTITLEMENT, True)


def allow(rid="a", *conditions):
    return {"id": rid, "effect": "allow", "conditions": list(conditions)}


def deny(rid="d", *conditions):
    return {"id": rid, "effect": "deny", "conditions": list(conditions)}


def review(rid="r", *conditions):
    return {"id": rid, "effect": "review", "conditions": list(conditions)}


def C(field, op, value=None, *, frm=None):
    c = {"field": field, "op": op}
    if frm is not None:
        c["value_from"] = frm
    else:
        c["value"] = value
    return c


OWNER = C("resource.owner_id", "eq", frm="principal.delegated_user_id")


def policy(rules, *, pid=None, version=1, enabled=True, agents=(AGENT,), ops=("orders.refund",), agent_type=None,
           org=ORG, svc=SVC) -> Policy:
    target = {"agent_ids": list(agents), "operation_ids": list(ops)}
    if agent_type:
        target["agent_type"] = agent_type
    t, r = parse_definition(target, rules)
    return Policy(pid or str(uuid.uuid4()), org, svc, version, enabled, t, r)


def context(*, agent_type="independent", op="orders.refund", method="POST", agent=AGENT, org=ORG, svc=SVC,
            user=None, owner="user-1", resource=True, attrs=None, body=None, path=None, query=None,
            boundaries=None, delegation=None, task=None) -> AuthorizationContext:
    delegated = agent_type == "delegated"
    if delegated and user is None:
        user = "user-1"
    return AuthorizationContext(
        principal=Principal(org, agent, "cred-1", agent_type, user if delegated else None),
        action=Action(svc, "ep-1", op, method),
        resource=Resource("order", "1042", owner, attrs or {}) if resource else None,
        request=RequestData(path or {"order_id": "1042"}, query or {}, body),
        boundaries=BOUNDS + ((ENTITLEMENT,) if delegated else ()) if boundaries is None else boundaries,
        delegation=delegation or (DelegationContext(REQ, True, user, True) if delegated else DelegationContext(NA)),
        task=task or TaskContext(NA),
    )
