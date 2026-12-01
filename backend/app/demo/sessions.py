"""Exclusive demonstration sessions: acquire, authenticate, end, clean up, recover (Specification 10).

Invariants:
- At most one session holds the slot (`provisioning` or `active`): a partial unique index plus a lock on the single
  `demo_control` row.
- Agent credentials and the fictional customer password live only in this process's memory (the vault). A session
  whose vault entry is gone (crash, restart, another process) is stale and can never act again.
- Cleanup is idempotent and resumable: it revokes the session's credentials and every delegation of its fictional
  customers (cascading to tasks and their credentials), rejects pending approvals under those delegations, and
  suspends the fictional customers in MerchantHub. Records and audit events are kept.
- No transaction is held across a network call.
"""
import asyncio
import logging
import secrets
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from app.audit.service import AuditContext, audit
from app.core.errors import ApiError
from app.delegation import service as delegation_service
from app.demo.accesscode import verify_code
from app.demo.evidence import session_delegations
from app.demo.hub import DemoHubClient, HubUnavailable
from app.demo.models import LIVE, DemoControl, DemoSession
from app.identity.agents import AgentService
from app.identity.models import Administrator, Agent
from app.identity.schemas import CredentialCreate
from app.identity.tokens import hash_token
from app.organizations.models import Organization
from app.organizations.seed import DEMO_ORG_SLUG

log = logging.getLogger("warden.demo")
OPERATOR_USERNAME = "demo-operator"
TOKEN_PREFIX = "wdv_"
PROVISIONING_GRACE = timedelta(minutes=2)
FAILURES_WINDOW_SECONDS, FAILURES_LIMIT, COOLDOWN_SECONDS = 600, 30, 60
STEP_LOCK_TIMEOUT = 45.0
PROCESS_LOCK_KEY = 0x5761726465_6E44  # "WardenD": one demonstration process per database
AGENT_NAMES = {"scout": "Inventory Scout", "assistant": "Shopping Assistant"}


@dataclass(frozen=True)
class Operator:
    """The internal demo-operator administrator. Never a session: only the identity recorded for scoped actions."""
    administrator_id: uuid.UUID
    organization_id: uuid.UUID


def new_visitor_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def visitor_csrf_for(token: str) -> str:
    import hashlib
    return hashlib.sha256(("warden-demo-csrf:" + token).encode()).hexdigest()


class DemoService:
    def __init__(self, app) -> None:
        self._app = app
        self._factory = app.state.session_factory
        self._settings = app.state.settings
        self.epoch = uuid.uuid4()  # this process; vault entries are valid only for it
        self.vault: dict[uuid.UUID, dict] = {}
        self.locks: dict[uuid.UUID, asyncio.Lock] = {}
        self._failures: deque[float] = deque()
        self._cooldown_until = 0.0
        self.hub = DemoHubClient(self._settings, app.state.upstream)
        from app.demo.runner import ScenarioRunner
        self.runner = ScenarioRunner(self)

    # ------------------------------------------------------------------ single process
    async def claim_single_process(self) -> None:
        """The vault, the step locks and in-flight work live in this process. A PostgreSQL advisory lock, held on a
        dedicated connection for the process's lifetime, makes a second worker or container fail at startup instead
        of silently serving sessions it cannot see."""
        from sqlalchemy import text
        connection = await self._app.state.engine.connect()
        try:
            claimed = await connection.scalar(text("select pg_try_advisory_lock(:key)"), {"key": PROCESS_LOCK_KEY})
        except Exception:
            await connection.close()
            raise
        if not claimed:
            await connection.close()
            raise RuntimeError("another Warden process already serves the demonstration: run exactly one backend worker")
        self._process_lock = connection

    async def release_single_process(self) -> None:
        connection = getattr(self, "_process_lock", None)
        if connection is not None:
            from sqlalchemy import text
            self._process_lock = None
            try:  # a pooled connection outlives close(): unlock explicitly
                await connection.scalar(text("select pg_advisory_unlock(:key)"), {"key": PROCESS_LOCK_KEY})
            finally:
                await connection.close()

    # ------------------------------------------------------------------ helpers
    def lock_for(self, session_id: uuid.UUID) -> asyncio.Lock:
        return self.locks.setdefault(session_id, asyncio.Lock())

    async def _operator(self, session) -> Operator:
        row = await session.execute(select(Administrator.id, Administrator.organization_id)
                                    .join(Organization, Organization.id == Administrator.organization_id)
                                    .where(Administrator.username == OPERATOR_USERNAME, Organization.slug == DEMO_ORG_SLUG))
        found = row.one_or_none()
        if found is None:
            raise ApiError("demo_unavailable")
        return Operator(found[0], found[1])

    def _agents(self, session, operator: Operator) -> AgentService:
        s = self._settings
        return AgentService(session, operator.organization_id, default_ttl_seconds=s.agent_credential_default_ttl_seconds,
                            max_ttl_seconds=s.agent_credential_max_ttl_seconds)

    def _stale(self, row: DemoSession, now: datetime) -> str | None:
        if row.status == "provisioning":
            if row.process_epoch != self.epoch or row.created_at <= now - PROVISIONING_GRACE:
                return "interrupted"
            return None
        if row.process_epoch != self.epoch or row.id not in self.vault:
            return "interrupted"
        if row.expires_at <= now:
            return "expired"
        if row.last_seen_at <= now - timedelta(seconds=self._settings.demo_idle_seconds):
            return "idle"
        return None

    def _check_failures(self) -> None:
        now = time.monotonic()
        if now < self._cooldown_until:
            raise ApiError("rate_limited", headers={"Retry-After": str(int(self._cooldown_until - now) + 1)})
        while self._failures and self._failures[0] < now - FAILURES_WINDOW_SECONDS:
            self._failures.popleft()

    def _record_failure(self) -> None:
        self._failures.append(time.monotonic())
        if len(self._failures) >= FAILURES_LIMIT:
            self._cooldown_until = time.monotonic() + COOLDOWN_SECONDS
            self._failures.clear()

    async def _audit(self, event: str, session_id: uuid.UUID, request_id: uuid.UUID | None, **metadata) -> None:
        async with self._factory() as session, session.begin():
            operator = await self._operator(session)
            await audit.record(session, AuditContext("system", None, request_id), organization_id=operator.organization_id,
                               event_type=event, target_type="demo_session", target_id=session_id,
                               metadata={"demo_session_id": str(session_id), **metadata})

    # ------------------------------------------------------------------ availability
    async def availability(self) -> dict:
        now = datetime.now(UTC)
        async with self._factory() as session:
            live = await session.scalar(select(DemoSession).where(DemoSession.status.in_(LIVE)))
        if live is None or self._stale(live, now):
            async with self._factory() as session:
                try:  # the same limit acquisition applies: never advertise a slot that would be refused
                    await self._check_capacity(session, now)
                except ApiError as exc:
                    return {"available": False, "retry_after_seconds": exc.extra["retry_after_seconds"], "reason": "capacity"}
            return {"available": True, "retry_after_seconds": None, "reason": None}
        return {"available": False, "retry_after_seconds": self._remaining(live, now), "reason": "busy"}

    def _remaining(self, row: DemoSession, now: datetime) -> int:
        idle_end = row.last_seen_at + timedelta(seconds=self._settings.demo_idle_seconds)
        return max(1, int((min(row.expires_at, idle_end) - now).total_seconds()))

    # ------------------------------------------------------------------ acquire
    async def acquire(self, code: str, request_id: uuid.UUID) -> tuple[DemoSession, str, str]:
        """Returns (session, cookie token, customer password). The access code check precedes the slot lock."""
        self._check_failures()
        async with self._factory() as session:
            stored = await session.scalar(select(DemoControl.access_code_hash).where(DemoControl.id == 1))
        if not verify_code(stored, code):
            self._record_failure()
            raise ApiError("invalid_access_code")
        now = datetime.now(UTC)
        prefix = "d" + secrets.token_hex(4)
        previous: uuid.UUID | None = None
        try:
            async with self._factory() as session, session.begin():
                await session.scalar(select(DemoControl).where(DemoControl.id == 1).with_for_update())  # serializes acquisitions
                operator = await self._operator(session)
                live = await session.scalar(select(DemoSession).where(DemoSession.status.in_(LIVE)).with_for_update())
                if live is not None:
                    reason = self._stale(live, now)
                    if reason is None:
                        raise ApiError("demo_busy", extra={"retry_after_seconds": self._remaining(live, now)})
                await self._check_capacity(session, now)  # under the lock: concurrent acquisitions cannot both pass
                if live is not None:
                    self._mark_ending(live, reason, now)
                    previous = live.id
                row = DemoSession(organization_id=operator.organization_id, status="provisioning", process_epoch=self.epoch,
                                  fixture_prefix=prefix, expires_at=now + timedelta(seconds=self._settings.demo_session_seconds))
                session.add(row)
                await session.flush()
                new_id = row.id
        except IntegrityError:
            raise ApiError("demo_busy", extra={"retry_after_seconds": 5}) from None  # a concurrent acquisition won
        if previous is not None:
            self.vault.pop(previous, None)
            await self._audit("demo.session_ended", previous, request_id, reason="superseded_stale")
        await self.sweep(request_id)
        try:
            fixtures = await self.hub.create_fixtures(prefix, request_id)
            async with self._factory() as session, session.begin():
                operator = await self._operator(session)
                row = await session.scalar(select(DemoSession).where(DemoSession.id == new_id).with_for_update())
                agents = await self._agent_ids(session, operator)
                service = self._agents(session, operator)
                ctx = AuditContext("system", None, request_id)
                ttl = self._settings.demo_session_seconds + 60
                tokens, credential_ids = {}, []
                for key in ("scout", "assistant"):
                    credential, token = await service.issue_credential(agents[key], CredentialCreate(label=f"demo-{prefix}-{key}", ttl_seconds=ttl), ctx)
                    tokens[key] = token
                    credential_ids.append({"agent_id": str(agents[key]), "credential_id": str(credential.id)})
                cookie = new_visitor_token()
                row.status, row.token_hash, row.last_seen_at = "active", hash_token(cookie), datetime.now(UTC)
                row.credential_ids = credential_ids
                row.fixtures = {"customers": fixtures["customers"], "orders": fixtures["orders"]}  # never the password
                await audit.record(session, ctx, organization_id=operator.organization_id, event_type="demo.session_started",
                                   target_type="demo_session", target_id=row.id,
                                   metadata={"demo_session_id": str(row.id), "fixture_prefix": prefix})
                # Before the commit makes the row active: an active row without a vault entry reads as stale, and a
                # concurrent acquisition would otherwise take over the slot in that window. _fail removes it on error.
                self.vault[new_id] = {"tokens": tokens, "customer_password": fixtures["own_customer_password"]}
        except Exception as exc:
            await self._fail(new_id, request_id)
            if isinstance(exc, (HubUnavailable, ApiError)):
                raise ApiError("demo_unavailable") from None
            raise
        async with self._factory() as session:
            row = await session.scalar(select(DemoSession).where(DemoSession.id == new_id))
        return row, cookie, fixtures["own_customer_password"]

    async def _agent_ids(self, session, operator: Operator) -> dict[str, uuid.UUID]:
        rows = (await session.execute(select(Agent.name, Agent.id).where(
            Agent.organization_id == operator.organization_id, Agent.name.in_(AGENT_NAMES.values())))).all()
        by_name = dict(rows)
        if set(by_name) != set(AGENT_NAMES.values()):
            raise ApiError("demo_unavailable")
        return {key: by_name[name] for key, name in AGENT_NAMES.items()}

    async def _fail(self, session_id: uuid.UUID, request_id: uuid.UUID) -> None:
        async with self._factory() as session, session.begin():
            await session.execute(update(DemoSession).where(DemoSession.id == session_id).values(
                status="failed", token_hash=None, ended_at=datetime.now(UTC), end_reason="provisioning_failed"))
        self.vault.pop(session_id, None)
        await self.cleanup(session_id, request_id)

    async def _check_capacity(self, session, now: datetime) -> None:
        """Every created session (whatever its outcome) creates MerchantHub fixtures and records: bound them."""
        s = self._settings
        for window, limit in ((timedelta(hours=1), s.demo_max_sessions_per_hour), (timedelta(days=1), s.demo_max_sessions_per_day)):
            created = list((await session.scalars(select(DemoSession.created_at).where(DemoSession.created_at > now - window)
                                                  .order_by(DemoSession.created_at).limit(limit))).all())
            if len(created) >= limit:
                retry = max(1, int((created[0] + window - now).total_seconds()) + 1)
                raise ApiError("demo_capacity_reached", headers={"Retry-After": str(retry)}, extra={"retry_after_seconds": retry})

    @staticmethod
    def _mark_ending(row: DemoSession, reason: str, now: datetime) -> None:
        row.status, row.token_hash, row.ended_at, row.end_reason = "ending", None, now, reason

    # ------------------------------------------------------------------ authenticate
    async def authenticate(self, token: str | None, request_id: uuid.UUID, *, touch: bool = True) -> DemoSession:
        if not token or not token.startswith(TOKEN_PREFIX) or len(token) > 100:
            raise ApiError("demo_session_ended")
        async with self._factory() as session:
            row = await session.scalar(select(DemoSession).where(DemoSession.token_hash == hash_token(token)))
        if row is None or row.status != "active":
            raise ApiError("demo_session_ended")
        reason = self._stale(row, datetime.now(UTC))
        if reason is not None:
            await self.end(row.id, reason, request_id)
            raise ApiError("demo_session_ended")
        if touch:
            async with self._factory() as session, session.begin():
                await session.execute(update(DemoSession).where(DemoSession.id == row.id, DemoSession.status == "active")
                                      .values(last_seen_at=datetime.now(UTC)))
        return row

    # ------------------------------------------------------------------ end and cleanup
    async def end(self, session_id: uuid.UUID, reason: str, request_id: uuid.UUID | None, *, wait: bool = True) -> None:
        """Waits for an in-flight step of this session (bounded), then ends it and cleans up."""
        lock = self.lock_for(session_id)
        try:
            if wait:
                await asyncio.wait_for(lock.acquire(), timeout=STEP_LOCK_TIMEOUT)
                acquired = True
            else:
                acquired = False
        except asyncio.TimeoutError:
            acquired = False  # the step is bounded by its own timeouts; end regardless, it can no longer authenticate
        try:
            async with self._factory() as session, session.begin():
                row = await session.scalar(select(DemoSession).where(DemoSession.id == session_id).with_for_update())
                if row is not None and row.status in LIVE:
                    self._mark_ending(row, reason, datetime.now(UTC))
                    ended_now = True
                else:
                    ended_now = False
            self.vault.pop(session_id, None)
            if ended_now:
                await self._audit("demo.session_ended", session_id, request_id, reason=reason)
            await self.cleanup(session_id, request_id)
        finally:
            if acquired:
                lock.release()
            self.locks.pop(session_id, None)

    async def cleanup(self, session_id: uuid.UUID, request_id: uuid.UUID | None) -> bool:
        """Idempotent and resumable. Returns True when both parts are complete."""
        async with self._factory() as session:
            row = await session.scalar(select(DemoSession).where(DemoSession.id == session_id))
        if row is None or row.status in LIVE:
            return False  # never clean up a session that still holds the slot
        warden_done, hub_done = row.warden_cleanup_done, row.hub_cleanup_done
        if not warden_done:
            warden_done = await self._cleanup_warden(row, request_id)
        if not hub_done and row.fixtures is not None:
            try:
                await self.hub.suspend_fixtures(row.fixture_prefix, request_id or uuid.uuid4())
                hub_done = True
            except HubUnavailable:
                log.warning("demo.cleanup_hub_pending", extra={"event": "demo.cleanup_hub_pending"})
        elif row.fixtures is None:
            hub_done = True  # nothing was created in MerchantHub, or creation failed before the row recorded it
            if row.status == "failed":
                try:  # fixtures may exist even though recording failed: suspension is idempotent and harmless
                    await self.hub.suspend_fixtures(row.fixture_prefix, request_id or uuid.uuid4())
                except HubUnavailable:
                    hub_done = False
        async with self._factory() as session, session.begin():
            values = {"warden_cleanup_done": warden_done, "hub_cleanup_done": hub_done}
            if warden_done and hub_done:
                values["status"] = "ended" if row.status != "failed" else "failed"
            await session.execute(update(DemoSession).where(DemoSession.id == session_id, DemoSession.status.not_in(LIVE)).values(**values))
        if warden_done and hub_done and not (row.warden_cleanup_done and row.hub_cleanup_done):
            await self._audit("demo.session_cleaned", session_id, request_id)
        return warden_done and hub_done

    async def _cleanup_warden(self, row: DemoSession, request_id: uuid.UUID | None) -> bool:
        ctx_request = request_id or uuid.uuid4()
        approval_ids: list[uuid.UUID] = []
        async with self._factory() as session, session.begin():
            operator = await self._operator(session)
            ctx = AuditContext("admin", operator.administrator_id, ctx_request)
            service = self._agents(session, operator)
            for entry in row.credential_ids:
                try:
                    await service.revoke_credential(uuid.UUID(entry["agent_id"]), uuid.UUID(entry["credential_id"]), ctx)
                    await self._operator_audit(session, operator, ctx, row.id, "credential_revoked", entry["credential_id"])
                except ApiError as exc:
                    if exc.code not in ("invalid_transition", "not_found"):
                        raise
            # Every delegation of this session's fictional customers or started by its bootstrap credential.
            delegations = await session_delegations(session, operator.organization_id, row)
            ids = [d.id for d in delegations]
            for d in delegations:
                if d.status == "active":
                    await delegation_service.revoke_delegation(session, operator.organization_id, d.id, by="admin", ctx=ctx)
                    await self._operator_audit(session, operator, ctx, row.id, "delegation_revoked", str(d.id))
            if ids:
                from app.approvals.models import Approval
                approval_ids = list((await session.scalars(select(Approval.id).where(
                    Approval.organization_id == operator.organization_id, Approval.delegation_id.in_(ids),
                    Approval.status == "pending"))).all())
        gateway = self._app.state.gateway
        for approval_id in approval_ids:
            try:
                await gateway.reject_approval(approval_id, operator, "demo session ended", ctx_request)
                async with self._factory() as session, session.begin():
                    await self._operator_audit(session, operator, AuditContext("admin", operator.administrator_id, ctx_request),
                                               row.id, "approval_rejected", str(approval_id))
            except ApiError as exc:
                if exc.code not in ("invalid_transition", "not_found"):
                    return False
        return True

    @staticmethod
    async def _operator_audit(session, operator: Operator, ctx: AuditContext, session_id: uuid.UUID, action: str, target: str) -> None:
        """Every demo-operator action names the demonstration session responsible for it."""
        await audit.record(session, ctx, organization_id=operator.organization_id, event_type="demo.operator_action",
                           target_type="demo_session", target_id=session_id,
                           metadata={"demo_session_id": str(session_id), "action": action, "target_id": target})

    # ------------------------------------------------------------------ sweep and recovery
    async def sweep(self, request_id: uuid.UUID | None, limit: int = 10) -> None:
        async with self._factory() as session:
            ids = list((await session.scalars(select(DemoSession.id).where(
                DemoSession.status.not_in(LIVE),
                or_(DemoSession.warden_cleanup_done.is_(False), DemoSession.hub_cleanup_done.is_(False)))
                .order_by(DemoSession.created_at).limit(limit))).all())
        for session_id in ids:
            try:
                await self.cleanup(session_id, request_id)
            except Exception:
                log.warning("demo.cleanup_failed", extra={"event": "demo.cleanup_failed"})

    async def recover(self) -> None:
        """At startup: any live session belongs to an earlier process, so its credentials are gone. End it."""
        now = datetime.now(UTC)
        async with self._factory() as session, session.begin():
            rows = (await session.scalars(select(DemoSession).where(DemoSession.status.in_(LIVE)).with_for_update())).all()
            for row in rows:
                self._mark_ending(row, "interrupted", now)
            ended = [r.id for r in rows]
        for session_id in ended:
            await self._audit("demo.session_ended", session_id, None, reason="interrupted")
        await self.sweep(None, limit=50)

    async def force_end(self, request_id: uuid.UUID | None) -> uuid.UUID | None:
        async with self._factory() as session:
            live = await session.scalar(select(DemoSession).where(DemoSession.status.in_(LIVE)))
        if live is None:
            await self.sweep(request_id)
            return None
        await self.end(live.id, "owner_force_end", request_id, wait=False)
        await self.sweep(request_id)
        return live.id
