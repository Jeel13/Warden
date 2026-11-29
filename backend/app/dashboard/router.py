"""Organization-scoped dashboard statistics. Counts only: no percentages, trends or fabricated history.

Semantics (README "Dashboard metrics"):
- original requests are agent submissions (`api_requests.origin = 'agent'`); approval executions are counted apart;
- decision counts are for the window; `rejected` means the request ended before any decision;
- outcome, approval, agent, service, delegation and task figures are current state, not windowed."""
from datetime import UTC, datetime, timedelta
from typing import Literal
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text
from app.core.transaction import transaction
from app.identity.admin_auth import AdminPrincipal
from app.identity.admin_deps import current_admin

router = APIRouter(prefix="/api/v1/dashboard", tags=["dashboard"])
Window = Literal["24h", "7d", "30d"]
UNRECORDED_AFTER = timedelta(minutes=5)


def window_bounds(window: str, now: datetime) -> tuple[datetime, timedelta, int]:
    """Bucket-aligned start, bucket size and bucket count. 24h: this hour and the 23 before it (UTC)."""
    if window == "24h":
        return now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23), timedelta(hours=1), 24
    days = 7 if window == "7d" else 30
    return now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1), timedelta(days=1), days


_SUMMARY = text("""
select
  (select count(*) filter (where status = 'active') from agents where organization_id = :o) as agents_active,
  (select count(*) filter (where status = 'suspended') from agents where organization_id = :o) as agents_suspended,
  (select count(*) filter (where status = 'revoked') from agents where organization_id = :o) as agents_revoked,
  (select count(*) from agents where organization_id = :o) as agents_total,
  (select count(*) from services where organization_id = :o) as services_registered,
  (select count(*) filter (where enabled) from services where organization_id = :o) as services_enabled,
  (select count(*) filter (where enabled) from policies where organization_id = :o) as policies_enabled,
  r.total, r.allow, r.deny, r.review, r.rejected,
  (select count(*) from api_requests where organization_id = :o and origin = 'approval_execution' and created_at >= :since)
    as approval_executions,
  (select count(*) from api_requests where organization_id = :o and execution_status = 'unknown') as outcomes_unknown,
  (select count(*) from api_requests where organization_id = :o and execution_status = 'dispatching' and created_at < :stale)
    as outcomes_unrecorded,
  (select count(*) from approvals where organization_id = :o and status = 'pending' and expires_at > :now) as approvals_pending,
  (select count(*) from approvals where organization_id = :o and status = 'executing') as approvals_executing,
  (select count(*) from approvals where organization_id = :o and status = 'unknown') as approvals_unknown,
  (select count(*) from delegations where organization_id = :o and status = 'active' and expires_at > :now) as delegations_active,
  (select count(*) from task_grants where organization_id = :o and status = 'active' and expires_at > :now) as tasks_active
from (
  select count(*) as total,
         count(*) filter (where decision = 'ALLOW') as allow,
         count(*) filter (where decision = 'DENY') as deny,
         count(*) filter (where decision = 'REVIEW') as review,
         count(*) filter (where decision is null and completed_at is not null) as rejected
  from api_requests where organization_id = :o and origin = 'agent' and created_at >= :since
) r
""")

_ACTIVITY = text("""
with buckets as (
  select generate_series(cast(:since as timestamptz), cast(:last as timestamptz), cast(:step as interval)) as start
)
select b.start,
       count(r.id) filter (where r.decision = 'ALLOW') as allow,
       count(r.id) filter (where r.decision = 'DENY') as deny,
       count(r.id) filter (where r.decision = 'REVIEW') as review,
       count(r.id) filter (where r.decision is null and r.completed_at is not null) as rejected
from buckets b
left join api_requests r
  on r.organization_id = :o and r.origin = 'agent' and r.created_at >= b.start and r.created_at < b.start + cast(:step as interval)
group by b.start order by b.start
""")


@router.get("/summary")
async def summary(request: Request, window: Window = Query("24h"), principal: AdminPrincipal = Depends(current_admin)):
    now = datetime.now(UTC)
    since, _, _ = window_bounds(window, now)
    async with transaction(request) as session:
        m = (await session.execute(_SUMMARY, {"o": principal.organization_id, "since": since, "now": now,
                                              "stale": now - UNRECORDED_AFTER})).mappings().one()
    return {
        "window": window, "since": since.isoformat(), "generated_at": now.isoformat(),
        "agents": {"active": m["agents_active"], "suspended": m["agents_suspended"], "revoked": m["agents_revoked"],
                   "total": m["agents_total"]},
        "services": {"registered": m["services_registered"], "enabled": m["services_enabled"]},
        "policies": {"enabled": m["policies_enabled"]},
        "requests": {"total": m["total"], "allow": m["allow"], "deny": m["deny"], "review": m["review"], "rejected": m["rejected"]},
        "approval_executions": {"total": m["approval_executions"]},
        "outcomes": {"unknown": m["outcomes_unknown"], "unrecorded": m["outcomes_unrecorded"]},
        "approvals": {"pending": m["approvals_pending"], "executing": m["approvals_executing"], "unknown": m["approvals_unknown"]},
        "delegations": {"active": m["delegations_active"]},
        "tasks": {"active": m["tasks_active"]},
    }


@router.get("/activity")
async def activity(request: Request, window: Window = Query("24h"), principal: AdminPrincipal = Depends(current_admin)):
    now = datetime.now(UTC)
    since, step, count = window_bounds(window, now)
    async with transaction(request) as session:
        rows = (await session.execute(_ACTIVITY, {"o": principal.organization_id, "since": since,
                                                  "last": since + step * (count - 1), "step": step})).mappings().all()
    return {
        "window": window, "bucket": "hour" if window == "24h" else "day",
        "buckets": [{"start": r["start"].astimezone(UTC).isoformat(), "allow": r["allow"], "deny": r["deny"],
                     "review": r["review"], "rejected": r["rejected"]} for r in rows],
    }
