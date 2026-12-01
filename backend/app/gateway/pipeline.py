"""The gateway enforcement pipeline.

Authenticate, record, validate the raw path, resolve, validate the request, load policies, compute hard
boundaries, retrieve trusted context, evaluate, persist the decision, and only then dispatch. Each step
is a method so later specifications (delegation, task reservation, approval execution) can reuse the
sequence. The pipeline calls the existing authenticator, resolver, loader and evaluator.

No database transaction is open while an HTTP call is in flight. Every failure before a persisted ALLOW
means no business operation was sent."""

import hashlib
import json
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from dataclasses import dataclass
from typing import Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.urls import InvalidOrigin, normalize_origin
from app.gateway.bodyschema import BodyInvalid, validate_body
from app.gateway.contextparse import ContextInvalid, parse_resource_context
from app.gateway.rawpath import GatewayPathError, parse_gateway_path
from app.gateway.reasons import EXPLANATIONS, external_explanation, external_reason, is_early_final
from app.delegation.identity_client import IdentityUnavailable
from app.gateway.delegated import (
    Authority, Control, budget_problem, idempotency_scope, legacy_idempotency_scopes, load_authority, load_control, request_hash,
)
from app.gateway.recorder import PersistenceFailure, RequestRecorder, ReservationRefused, ReservationRequest
from app.delegation.models import BudgetReservation
from app.gateway.upstream import (
    MAX_CONTEXT_BYTES, MAX_RESPONSE_BYTES, UpstreamClient, UpstreamInvalid, UpstreamNotSent, UpstreamUnknown,
)
from app.gateway.upstream_headers import (
    MUTATING_METHODS, InvalidIdempotencyKey, build_upstream_headers, derive_idempotency_key,
    parse_client_idempotency_key,
)
from app.identity.authenticator import AgentAuthenticationError, AgentPrincipal, authenticate_agent
from app.identity.enums import AgentStatus, AgentType
from app.identity.models import Agent
from app.policies.context import (
    Action, Applicability, AuthorizationContext, BoundaryKind, DelegationContext, HardBoundary, Principal,
    RequestData, Resource, TaskContext,
)
from app.policies.domain import Decision, DecisionKind, Policy
from app.audit.service import AuditContext, audit
from app.policies.evaluator import applicable_policy_versions, evaluate
from app.policies.service import load_policies
from app.policies.strictjson import StrictJsonError, loads_strict
from app.services.lookup import Route, resolve_route
from app.services.paths import InvalidPath, param_names, parse_template, render_template
from app.services.resolver import ResolutionError

security_log = logging.getLogger("warden.security")
MAX_REQUEST_BODY_BYTES = 8 * 1024
APPROVAL_TTL = timedelta(minutes=5)

_RESOLUTION_ERRORS = {
    "service_not_found": "not_found", "service_disabled": "not_found", "operation_not_found": "not_found",
    "endpoint_disabled": "not_found", "method_not_allowed": "method_not_allowed",
    "invalid_path": "invalid_path", "invalid_method": "method_not_allowed",
}
_SYSTEM_DENIAL_API_CODE = {
    "policy_unavailable": "dependency_unavailable", "context_unavailable": "dependency_unavailable",
    "destination_not_allowed": "dependency_unavailable", "entitlement_unavailable": "dependency_unavailable",
    "context_invalid": "upstream_invalid_response",
}


class Reject(Exception):
    """A failure before any decision. Carries the external code and the precise internal reason."""

    def __init__(self, error_code: str, reason_code: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(error_code)
        self.error_code, self.reason_code, self.headers = error_code, reason_code, headers


class ContextFailure(Exception):
    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


@dataclass(frozen=True)
class Authorized:
    decision: Decision
    policies: list
    context: AuthorizationContext
    authority: Authority | None
    control: Control | None
    reservation: ReservationRequest | None


@dataclass(frozen=True)
class ValidatedRequest:
    """The one representation used for policy evaluation and, serialized, for the upstream call."""

    path_params: dict[str, str]
    body: dict[str, Any] | None
    body_bytes: bytes | None
    client_idempotency_key: str | None


def _system_decision(code: str) -> Decision:
    return Decision(DecisionKind.DENY, code, EXPLANATIONS[code])


class GatewayPipeline:
    def __init__(self, *, settings: Settings, session_factory: async_sessionmaker[AsyncSession], upstream: UpstreamClient,
                 identity=None) -> None:
        self._settings = settings
        self._factory = session_factory
        self._upstream = upstream
        if identity is None:
            from app.delegation.identity_client import IdentityClient
            identity = IdentityClient(settings, upstream)
        self._identity = identity
        self._allowed_origin = normalize_origin(settings.merchanthub_base_url)

    # ------------------------------------------------------------------ entry point
    async def handle(self, request: Request) -> Response:
        started = time.perf_counter()
        request_id = uuid.UUID(request.state.request_id)
        principal = await self._authenticate(request, request_id)
        recorder = RequestRecorder(self._factory, request_id, principal, request.method, started)
        try:
            await recorder.begin()
        except PersistenceFailure:
            self._log("gateway.record_failed", request_id, "begin")
            raise ApiError("dependency_unavailable") from None
        try:
            return await self._run(request, principal, recorder)
        except Reject as rejection:
            try:
                await recorder.reject(rejection.error_code, rejection.reason_code)
            except PersistenceFailure:
                self._log("gateway.record_failed", request_id, "reject")
            raise ApiError(rejection.error_code, headers=rejection.headers) from None

    # ------------------------------------------------------------------ step 1: authentication
    async def _authenticate(self, request: Request, request_id: uuid.UUID) -> AgentPrincipal:
        headers = request.headers.getlist("authorization")  # the Authorization header only: cookies never count
        try:
            async with self._factory() as session:
                return await authenticate_agent(session, headers[0] if len(headers) == 1 else None)
        except AgentAuthenticationError as exc:
            self._log("gateway.auth_failed", request_id, exc.reason)
            raise ApiError("invalid_credential", headers={"WWW-Authenticate": "Bearer"}) from None
        except Exception:
            self._log("gateway.auth_unavailable", request_id, "dependency")
            raise ApiError("dependency_unavailable") from None

    @staticmethod
    def _log(event: str, request_id: uuid.UUID, reason: str) -> None:
        # Bounded and sanitized: identifiers and fixed labels only, never headers, bodies or credentials.
        security_log.warning(event, extra={"request_id": str(request_id), "event": event, "reason": reason[:64]})

    # ------------------------------------------------------------------ steps 3 to 12
    async def _run(self, request: Request, principal: AgentPrincipal, recorder: RequestRecorder) -> Response:
        slug, path = self._parse_path(request)
        route = await self._resolve(principal, recorder, slug, request.method, path)
        control = await self._load_control(principal, route)
        recorder.trace.at("validation")
        validated = await self._validate_request(request, route, control, principal)
        recorder.trace.mark("validation", "passed")
        auth = await self._authorize(principal, route, validated, recorder, control)
        if auth.decision.kind is DecisionKind.REVIEW:
            recorder.trace.mark("approval", "pending")
            return await self._create_approval(principal, recorder, route, validated, auth)
        recorder.trace.mark("approval", "not_applicable")
        await self._enforce(recorder, auth.decision, auth.reservation)
        return await self._dispatch(request, principal, recorder, route, validated, authority=auth.authority, control=control,
                                    reservation=auth.reservation)

    async def _authorize(
        self, principal: AgentPrincipal, route: Route, validated: "ValidatedRequest", recorder: RequestRecorder,
        control: Control | None,
    ) -> "Authorized":
        """Every authorization step after request validation. DENY is recorded and raised here; ALLOW and REVIEW
        are returned with their final context, policies, authority and (for budget-consuming operations) the
        reservation to make. Shared by direct requests and approval execution."""
        recorder.trace.at("policy")
        policies, agent_active = await self._load_authorization_inputs(principal, route, recorder)
        authority = await self._load_authority(principal, route, validated, control, recorder)

        def context(resource: Resource | None, entitlement_ok: bool) -> AuthorizationContext:
            return self._context(principal, route, validated, resource=resource, policies=policies, agent_active=agent_active,
                                 authority=authority, entitlement_ok=entitlement_ok)

        # Deny early, before any upstream call, when the outcome cannot depend on the resource or entitlements.
        early = evaluate(policies, context(None, False))
        if early.kind is DecisionKind.DENY and is_early_final(early.reason_code) and early.reason_code != "boundary_customer_entitlement":
            await self._enforce(recorder, early)  # raises: DENY never dispatches

        entitlement_ok = False
        if authority is not None and authority.delegation.verified:
            entitlement_ok = await self._entitlement(principal, authority, route, recorder)
            if entitlement_ok:
                recorder.trace.mark("entitlement", "passed")
            early = evaluate(policies, context(None, entitlement_ok))
            if early.kind is DecisionKind.DENY and is_early_final(early.reason_code):
                await self._enforce(recorder, early)

        resource: Resource | None = None
        if route.endpoint.resource_context is None:
            recorder.trace.mark("resource", "not_applicable")
        else:
            recorder.trace.at("resource")
            try:
                resource = await self._fetch_context(route, validated, principal, recorder.request_id)
            except ContextFailure as failure:
                await self._enforce(recorder, _system_decision(failure.reason_code))
            if authority is not None and authority.subject is not None and resource.owner_id != authority.subject:
                await self._enforce(recorder, _system_decision("resource_not_owned"))  # looks like no_matching_allow externally
            recorder.trace.mark("resource", "passed")
            recorder.trace.at("policy")
        final = context(resource, entitlement_ok)
        decision = evaluate(policies, final)
        if decision.kind is DecisionKind.DENY:
            await self._enforce(recorder, decision)
        # Not a DENY: the evaluator verified every hard boundary, the delegation and the task (decision order).
        if authority is not None:
            recorder.trace.mark("delegation", "passed")
            recorder.trace.mark("task", "not_applicable" if authority.task.applicability is Applicability.NOT_APPLICABLE else "passed")
        recorder.trace.mark("policy", "review" if decision.kind is DecisionKind.REVIEW else "passed")
        reservation = None
        if authority is not None and control is not None and control.budget_field:
            recorder.trace.at("budget")
            reservation = await self._budget_check(principal, recorder, route, validated, authority, control)
            recorder.trace.mark("budget", "passed")
        else:
            recorder.trace.mark("budget", "not_applicable")
        return Authorized(decision, policies, final, authority, control, reservation)

    # ------------------------------------------------------------------ approvals: creation
    def _approval_scope(self, principal: AgentPrincipal, auth: "Authorized", route: Route, validated: "ValidatedRequest") -> str | None:
        if auth.reservation is not None:
            return auth.reservation.idempotency_scope  # the Specification 06 scope: one logical operation per key
        if validated.client_idempotency_key is None:
            return None  # without a key every request is a separate approval
        raw = f"approval:{principal.organization_id}:{principal.agent_id}:{principal.delegation_id or '-'}:{route.endpoint.operation_id}:{validated.client_idempotency_key}"
        return hashlib.sha256(raw.encode()).hexdigest()

    async def _create_approval(
        self, principal: AgentPrincipal, recorder: RequestRecorder, route: Route, validated: "ValidatedRequest", auth: "Authorized"
    ) -> Response:
        from app.approvals.binding import binding_hash
        from app.approvals.models import Approval
        from app.delegation.models import Delegation, TaskGrant
        from app.identity.models import Credential

        now = datetime.now(UTC)
        async with self._factory() as session:
            limits = [now + APPROVAL_TTL, await session.scalar(select(Credential.expires_at).where(Credential.id == principal.credential_id))]
            if principal.delegation_id is not None:
                limits.append(await session.scalar(select(Delegation.expires_at).where(Delegation.id == principal.delegation_id)))
            if principal.task_grant_id is not None:
                limits.append(await session.scalar(select(TaskGrant.expires_at).where(TaskGrant.id == principal.task_grant_id)))
        expires = min(x for x in limits if x is not None)
        if expires <= now + timedelta(seconds=1):
            await self._enforce(recorder, _system_decision("authority_changed"))
        request_json = {"operation_id": route.endpoint.operation_id, "method": route.endpoint.method,
                        "path_params": dict(validated.path_params), "body": validated.body,
                        "client_idempotency_key": validated.client_idempotency_key}
        values = dict(
            organization_id=principal.organization_id, agent_id=principal.agent_id, credential_id=principal.credential_id,
            delegation_id=auth.authority.delegation_id if auth.authority else None,
            task_grant_id=auth.authority.task_grant_id if auth.authority else None,
            service_id=route.service.id, endpoint_id=route.endpoint.endpoint_id, operation_id=route.endpoint.operation_id,
            http_method=route.endpoint.method, request=request_json,
            idempotency_scope=self._approval_scope(principal, auth, route, validated),
            policy_snapshot=[{"policy_id": pid, "version": v} for pid, v in applicable_policy_versions(auth.policies, auth.context)],
            review_requirements=[{"policy_id": m.policy_id, "policy_version": m.policy_version, "rule_id": m.rule_id}
                                 for m in auth.decision.review_requirements],
        )
        approval = Approval(id=uuid.uuid4(), api_request_id=recorder.request_id, status="pending", created_at=now, expires_at=expires,
                            request_hash=binding_hash(values), **values)
        logical = request_hash(route.endpoint.operation_id, validated.path_params, validated.body)
        try:
            approval, created = await recorder.create_approval(auth.decision, approval, logical)
        except ReservationRefused as refused:
            raise Reject(refused.reason, "idempotency") from None
        except PersistenceFailure:
            self._log("gateway.record_failed", recorder.request_id, "approval")
            raise ApiError("dependency_unavailable") from None
        status = approval.status if not (approval.status == "pending" and approval.expires_at <= now) else "expired"
        return JSONResponse(status_code=202, content={
            "request_id": str(recorder.request_id), "approval_id": str(approval.id), "status": status,
            "reason_code": "review_required", "expires_at": approval.expires_at.isoformat(),
            "status_url": f"/api/v1/agent/approvals/{approval.id}", "existing": not created})

    # ------------------------------------------------------------------ approvals: decision and execution
    async def _invalidate(self, approval_id: uuid.UUID, organization_id: uuid.UUID, reason: str, status: str = "invalidated",
                          actor: AuditContext | None = None) -> None:
        from app.approvals.models import Approval
        async with self._factory() as session, session.begin():
            a = await session.scalar(select(Approval).where(Approval.id == approval_id, Approval.organization_id == organization_id)
                                     .with_for_update())
            if a is None or a.status != "pending":
                return
            a.status, a.status_reason = status, reason[:64]
            await session.flush()
            await audit.record(session, actor or AuditContext("system"), organization_id=organization_id,
                               event_type=f"approval.{status}", target_type="approval", target_id=a.id, metadata={"reason": reason[:64]})

    async def reject_approval(self, approval_id: uuid.UUID, admin, note: str | None, request_id: uuid.UUID):
        from app.approvals.models import Approval
        ctx = AuditContext("admin", admin.administrator_id, request_id)
        async with self._factory() as session, session.begin():
            a = await session.scalar(select(Approval).where(Approval.id == approval_id, Approval.organization_id == admin.organization_id)
                                     .with_for_update())
            if a is None:
                raise ApiError("not_found")
            if a.status == "pending" and a.expires_at <= datetime.now(UTC):
                a.status, a.status_reason = "expired", "expired"
                await session.flush()
                await audit.record(session, ctx, organization_id=a.organization_id, event_type="approval.expired",
                                   target_type="approval", target_id=a.id)
                return a
            if a.status != "pending":
                raise ApiError("invalid_transition")
            a.status, a.decided_by, a.decided_at, a.decision_note = "rejected", admin.administrator_id, datetime.now(UTC), note
            await session.flush()
            await audit.record(session, ctx, organization_id=a.organization_id, event_type="approval.rejected",
                               target_type="approval", target_id=a.id, metadata={"has_note": note is not None})
            return a

    async def execute_approval(self, approval_id: uuid.UUID, admin, note: str | None, request_id: uuid.UUID) -> str:
        """Approve and execute the stored request at most once. Returns the resulting approval status."""
        from app.approvals.binding import binding_hash, binding_values
        from app.approvals.models import Approval
        from app.identity.authenticator import principal_for_credential
        from app.services.models import Endpoint, Service

        started = time.perf_counter()
        org = admin.organization_id
        admin_ctx = AuditContext("admin", admin.administrator_id, request_id)
        async with self._factory() as session:
            a = await session.scalar(select(Approval).where(Approval.id == approval_id, Approval.organization_id == org))
            if a is None:
                raise ApiError("not_found")
            if a.status == "pending" and a.expires_at <= datetime.now(UTC):
                await self._invalidate(a.id, org, "expired", status="expired", actor=admin_ctx)
                return "expired"
            if a.status != "pending":
                raise ApiError("invalid_transition")
            if binding_hash(binding_values(a)) != a.request_hash:
                await self._invalidate(a.id, org, "integrity", actor=admin_ctx)  # corrupted or tampered: fail closed
                return "invalidated"
            stored = a.request
            try:
                principal = await principal_for_credential(session, a.credential_id, org)
            except AgentAuthenticationError as exc:
                await self._invalidate(a.id, org, f"credential_{exc.reason}", actor=admin_ctx)
                return "invalidated"
            if (principal.agent_id, principal.delegation_id, principal.task_grant_id) != (a.agent_id, a.delegation_id, a.task_grant_id):
                await self._invalidate(a.id, org, "integrity", actor=admin_ctx)
                return "invalidated"
            service = await session.scalar(select(Service).where(Service.id == a.service_id, Service.organization_id == org))
            endpoint = await session.scalar(select(Endpoint).where(Endpoint.id == a.endpoint_id, Endpoint.organization_id == org))

        exec_id = uuid.uuid4()
        recorder = RequestRecorder(self._factory, exec_id, principal, a.http_method, started)
        recorder.approval_id = a.id
        try:
            await recorder.begin()
        except PersistenceFailure:
            raise ApiError("dependency_unavailable") from None
        try:
            if service is None or endpoint is None:
                raise Reject("not_found", "endpoint_unavailable")
            path = render_template(endpoint.path_template, stored["path_params"])
            route = await self._resolve(principal, recorder, service.slug, a.http_method, path)
            if route.endpoint.endpoint_id != a.endpoint_id or dict(route.endpoint.path_params) != stored["path_params"]:
                raise Reject("invalid_request", "endpoint_changed")
            control = await self._load_control(principal, route)
            recorder.trace.at("validation")
            validated = self._revalidate_body(route, stored)
            recorder.trace.mark("validation", "passed")
            auth = await self._authorize(principal, route, validated, recorder, control)
        except Reject as rejection:
            await self._record_reject(recorder, rejection)
            await self._invalidate(a.id, org, rejection.reason_code, actor=admin_ctx)
            return "invalidated"
        except (ApiError, InvalidPath) as exc:  # a current DENY (already recorded on the execution request) or a bad route
            reason = (getattr(exc, "extra", None) or {}).get("reason_code") or getattr(exc, "code", "invalid_path")
            await self._invalidate(a.id, org, reason, actor=admin_ctx)
            return "invalidated"

        current = [{"policy_id": pid, "version": v} for pid, v in applicable_policy_versions(auth.policies, auth.context)]
        if current != a.policy_snapshot:
            await self._record_reject(recorder, Reject("approval_invalidated", "policy_changed"))
            await self._invalidate(a.id, org, "policy_changed", actor=admin_ctx)
            return "invalidated"
        if auth.decision.kind is DecisionKind.REVIEW:
            needed = {(m.policy_id, m.policy_version, m.rule_id) for m in auth.decision.review_requirements}
            approved = {(r["policy_id"], r["policy_version"], r["rule_id"]) for r in a.review_requirements}
            if not needed <= approved:  # only the exact approved review requirements are satisfied
                await self._record_reject(recorder, Reject("approval_invalidated", "review_changed"))
                await self._invalidate(a.id, org, "review_changed", actor=admin_ctx)
                return "invalidated"

        recorder.trace.at("approval")
        recorder.trace.mark("approval", "passed")  # approved by an administrator; a refused claim fails a stage below
        try:
            await recorder.claim_approval(auth.decision, a.id, admin.administrator_id, note, auth.reservation)
        except ReservationRefused as refused:
            if refused.reason == "invalid_transition":
                await self._record_reject(recorder, Reject("invalid_transition", "already_decided"))
                raise ApiError("invalid_transition") from None
            await self._record_reject(recorder, Reject("approval_invalidated", refused.reason))
            await self._invalidate(a.id, org, refused.reason, status="expired" if refused.reason == "approval_expired" else "invalidated",
                                   actor=admin_ctx)
            return "expired" if refused.reason == "approval_expired" else "invalidated"
        except PersistenceFailure:
            self._log("gateway.record_failed", exec_id, "claim")
            await self._record_reject(recorder, Reject("dependency_unavailable", "claim_failed"))
            raise ApiError("dependency_unavailable") from None

        try:
            await self._dispatch(None, principal, recorder, route, validated, authority=auth.authority, control=control,
                                 reservation=auth.reservation)
        except ApiError as exc:
            if exc.code == "outcome_unrecorded":
                return "executing"  # possibly dispatched; never reclaimed
        async with self._factory() as session:
            return await session.scalar(select(Approval.status).where(Approval.id == a.id))

    async def _record_reject(self, recorder: RequestRecorder, rejection: Reject) -> None:
        try:
            await recorder.reject(rejection.error_code, rejection.reason_code)
        except PersistenceFailure:
            self._log("gateway.record_failed", recorder.request_id, "reject")

    def _revalidate_body(self, route: Route, stored: dict) -> "ValidatedRequest":
        """The stored body against the current registered schema. No new fields can enter here."""
        schema = route.endpoint.request_schema
        body = stored.get("body")
        if schema is None:
            if body is not None:
                raise Reject("invalid_request", "schema_changed")
            return ValidatedRequest(dict(route.endpoint.path_params), None, None, stored.get("client_idempotency_key"))
        try:
            checked = validate_body(schema, body)
        except BodyInvalid:
            raise Reject("invalid_request", "schema_changed") from None
        canonical = json.dumps(checked, sort_keys=True, separators=(",", ":")).encode()
        return ValidatedRequest(dict(route.endpoint.path_params), checked, canonical, stored.get("client_idempotency_key"))

    async def _load_control(self, principal: AgentPrincipal, route: Route) -> Control | None:
        try:
            async with self._factory() as session:
                return await load_control(session, principal, route)
        except Exception:
            raise Reject("dependency_unavailable", "control_unavailable") from None

    async def _load_authority(
        self, principal: AgentPrincipal, route: Route, validated: "ValidatedRequest", control: Control | None, recorder: RequestRecorder
    ) -> Authority | None:
        if principal.agent_type is not AgentType.DELEGATED:
            return None
        try:
            async with self._factory() as session:
                authority = await load_authority(session, principal, route, validated.path_params, control)
        except Exception:
            await self._enforce(recorder, _system_decision("policy_unavailable"))
            raise
        recorder.delegation_id, recorder.task_grant_id = authority.delegation_id, authority.task_grant_id
        return authority

    async def _entitlement(self, principal: AgentPrincipal, authority: Authority, route: Route, recorder: RequestRecorder) -> bool:
        """Current, authoritative customer entitlements, re-read on every delegated request."""
        try:
            entitlements = await self._identity.entitlements(authority.subject, recorder.request_id)
        except IdentityUnavailable:
            await self._enforce(recorder, _system_decision("entitlement_unavailable"))
            raise
        return entitlements.active and route.endpoint.operation_id in entitlements.operations

    async def _budget_check(
        self, principal: AgentPrincipal, recorder: RequestRecorder, route: Route, validated: "ValidatedRequest",
        authority: Authority, control: Control,
    ) -> ReservationRequest:
        """Idempotency and budget eligibility (read-only). ALLOW then reserves atomically; REVIEW only checks."""
        assert validated.body is not None and validated.client_idempotency_key is not None
        amount = validated.body.get(control.budget_field)
        if type(amount) is not int or amount < 1:
            raise Reject("invalid_request", "budget_amount")
        scope = idempotency_scope(principal, authority, route.endpoint.operation_id, validated.client_idempotency_key)
        digest = request_hash(route.endpoint.operation_id, validated.path_params, validated.body)
        async with self._factory() as session:
            # Pre-Specification 07 reservations of this delegation carry task-inclusive scopes (one per task).
            # Legacy rows are never created any more, so this set, computed here, is complete for the locked re-check.
            reserved_tasks = (await session.scalars(select(BudgetReservation.task_grant_id).distinct().where(
                BudgetReservation.organization_id == principal.organization_id,
                BudgetReservation.delegation_id == authority.delegation_id,
                BudgetReservation.task_grant_id.is_not(None)))).all()
            legacy = legacy_idempotency_scopes(principal, authority, route.endpoint.operation_id, validated.client_idempotency_key,
                                               reserved_tasks)
            existing = await session.scalar(select(BudgetReservation).where(BudgetReservation.idempotency_scope.in_((scope, *legacy)))
                                            .order_by(BudgetReservation.created_at).limit(1))
        if existing is not None:
            raise Reject("duplicate_request" if existing.request_hash == digest else "idempotency_key_conflict", "idempotency")
        problem = budget_problem(amount, authority.delegation_budget, needs_operations=False)
        if problem is None and (control.requires_task or authority.task_budget is not None):
            problem = budget_problem(amount, authority.task_budget, needs_operations=True)
        if problem is not None:
            await self._enforce(recorder, _system_decision(problem))
        return ReservationRequest(authority.delegation_id, authority.task_grant_id, amount, scope, digest, legacy)

    def _parse_path(self, request: Request) -> tuple[str, str]:
        try:
            return parse_gateway_path(request.scope.get("raw_path"), request.scope.get("root_path", ""))
        except GatewayPathError as exc:
            raise Reject("invalid_path", exc.reason) from None

    async def _resolve(self, principal: AgentPrincipal, recorder: RequestRecorder, slug: str, method: str, path: str) -> Route:
        try:
            async with self._factory() as session:
                route = await resolve_route(session, principal.organization_id, slug, method, path)
        except ResolutionError as exc:
            raise Reject(_RESOLUTION_ERRORS[exc.code], exc.code) from None  # unknown and disabled look identical
        except Exception:
            raise Reject("dependency_unavailable", "resolution_unavailable") from None
        recorder.set_route(route.service.id, route.endpoint.endpoint_id, route.endpoint.operation_id)
        recorder.trace.mark("organization", "passed")  # resolved within the principal's organization only
        recorder.trace.mark("resolution", "passed")
        return route

    # ------------------------------------------------------------------ step 4: request validation
    async def _validate_request(self, request: Request, route: Route, control: Control | None = None,
                                principal: AgentPrincipal | None = None) -> ValidatedRequest:
        if request.scope.get("query_string"):
            raise Reject("invalid_query", "query_not_supported")  # no operation declares query parameters
        method = request.method
        client_key = None
        if method in MUTATING_METHODS:
            try:
                client_key = parse_client_idempotency_key(request.headers.getlist("idempotency-key"))
            except InvalidIdempotencyKey:
                raise Reject("invalid_request", "idempotency_key") from None
        # Only credentials that can carry customer authority can consume a budget; others are denied later anyway.
        budget_consuming = (control is not None and control.budget_field is not None and principal is not None
                            and principal.purpose in ("delegated", "task"))
        if budget_consuming and client_key is None:
            raise Reject("idempotency_key_required", "idempotency_key_missing")

        schema = route.endpoint.request_schema
        params = dict(route.endpoint.path_params)
        if schema is None:
            async for chunk in request.stream():
                if chunk:
                    raise Reject("invalid_request", "body_not_allowed")
            return ValidatedRequest(params, None, None, client_key)

        content_types = request.headers.getlist("content-type")
        if len(content_types) != 1 or not self._is_json(content_types[0]):
            raise Reject("unsupported_media_type", "content_type")
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_REQUEST_BODY_BYTES):
            raise Reject("payload_too_large", "body_too_large")
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_REQUEST_BODY_BYTES:
                raise Reject("payload_too_large", "body_too_large")
            chunks.append(chunk)
        try:
            data = loads_strict(b"".join(chunks))
            body = validate_body(schema, data)
        except StrictJsonError:
            raise Reject("invalid_request", "body_json") from None
        except BodyInvalid as exc:
            raise Reject("invalid_request", f"body:{exc.path}"[:64]) from None
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        return ValidatedRequest(params, body, canonical, client_key)

    @staticmethod
    def _is_json(value: str) -> bool:
        media, *parameters = (part.strip().lower() for part in value.split(";"))
        return media == "application/json" and all(p in ("charset=utf-8", "charset=\"utf-8\"") for p in parameters)

    # ------------------------------------------------------------------ steps 5 to 8: inputs and context
    async def _load_authorization_inputs(
        self, principal: AgentPrincipal, route: Route, recorder: RequestRecorder
    ) -> tuple[list[Policy], bool]:
        try:
            async with self._factory() as session:
                policies = await load_policies(session, principal.organization_id, route.service.id, principal.agent_id)
                status = await session.scalar(select(Agent.status).where(
                    Agent.id == principal.agent_id, Agent.organization_id == principal.organization_id))
        except Exception:  # a corrupt stored policy or an unavailable database: deny, never skip
            await self._enforce(recorder, _system_decision("policy_unavailable"))
            raise  # unreachable: _enforce always raises for a DENY
        return policies, status == AgentStatus.ACTIVE.value

    def _context(
        self, principal: AgentPrincipal, route: Route, validated: ValidatedRequest, *, resource: Resource | None,
        policies: list[Policy], agent_active: bool, authority: Authority | None = None, entitlement_ok: bool = False,
    ) -> AuthorizationContext:
        org = str(principal.organization_id)
        # Hard boundaries come from checks against stored state, never constants.
        organization_ok = all(
            str(value) == org
            for value in (route.service.organization_id, route.endpoint_organization_id, *(p.organization_id for p in policies))
        )
        boundaries = [HardBoundary(BoundaryKind.ORGANIZATION, organization_ok), HardBoundary(BoundaryKind.AGENT_SCOPE, agent_active)]
        delegated = principal.agent_type is AgentType.DELEGATED
        subject = None
        if delegated:
            if authority is None:  # pragma: no cover - delegated agents always get an authority object
                authority = Authority(DelegationContext(Applicability.REQUIRED), TaskContext(Applicability.NOT_APPLICABLE),
                                      None, None, None, None, None)
            # Entitlement is satisfied only by a current, valid entitlement response for a verified delegation.
            boundaries.append(HardBoundary(BoundaryKind.CUSTOMER_ENTITLEMENT, bool(entitlement_ok and authority.delegation.verified)))
            delegation, task = authority.delegation, authority.task
            subject = authority.subject
        else:
            delegation = DelegationContext(Applicability.NOT_APPLICABLE)  # explicitly not applicable, not missing
            task = TaskContext(Applicability.NOT_APPLICABLE)  # tasks narrow delegations; independent agents have none
        return AuthorizationContext(
            principal=Principal(org, str(principal.agent_id), str(principal.credential_id), principal.agent_type.value, subject),
            action=Action(str(route.service.id), str(route.endpoint.endpoint_id), route.endpoint.operation_id, route.endpoint.method),
            resource=resource,
            request=RequestData(validated.path_params, {}, validated.body),
            boundaries=tuple(boundaries),
            delegation=delegation,
            task=task,
        )

    def _check_origin(self, route: Route) -> None:
        try:
            if normalize_origin(route.service.upstream_base_url) != self._allowed_origin:
                raise ValueError
        except (InvalidOrigin, ValueError):
            raise ContextFailure("destination_not_allowed") from None

    async def _fetch_context(self, route: Route, validated: ValidatedRequest, principal: AgentPrincipal, request_id: uuid.UUID) -> Resource:
        config = route.endpoint.resource_context
        assert config is not None
        self._check_origin(route)
        try:
            names = param_names(parse_template(config["context_path"]))
            path = render_template(config["context_path"], {n: validated.path_params[n] for n in names})
            expected_id = validated.path_params[config["id_param"]]
        except (InvalidPath, KeyError):
            raise ContextFailure("context_invalid") from None
        headers = build_upstream_headers(
            service_credential=self._settings.merchanthub_service_credential.get_secret_value(),
            organization_id=principal.organization_id, agent_id=principal.agent_id, request_id=request_id,
            method="GET", has_body=False, idempotency_key=None)
        try:
            response = await self._upstream.request(
                "GET", self._allowed_origin + path, headers, None,
                timeout_seconds=route.service.timeout_ms / 1000, max_bytes=MAX_CONTEXT_BYTES)
        except (UpstreamNotSent, UpstreamUnknown):
            raise ContextFailure("context_unavailable") from None
        except UpstreamInvalid:
            raise ContextFailure("context_invalid") from None
        if response.status == 404:
            raise ContextFailure("resource_unavailable")
        if response.status != 200:
            raise ContextFailure("context_unavailable")
        try:
            return parse_resource_context(json.loads(response.body), expected_type=config["resource_type"], expected_id=expected_id)
        except (ContextInvalid, ValueError):
            raise ContextFailure("context_invalid") from None

    # ------------------------------------------------------------------ steps 10 and 11: decision enforcement
    async def _enforce(self, recorder: RequestRecorder, decision: Decision, reservation: ReservationRequest | None = None) -> None:
        """Persist the decision. Returns only for ALLOW (with the dispatch intent, and any reservation, durable)."""
        if decision.kind is DecisionKind.ALLOW and reservation is not None:
            try:
                await recorder.decision_with_reservation(decision, reservation)
                return
            except ReservationRefused as refused:
                if refused.reason in ("duplicate_request", "idempotency_key_conflict"):
                    raise Reject(refused.reason, "idempotency") from None  # never dispatched twice
                decision = _system_decision(refused.reason)  # budget or authority changed: record a denial
            except PersistenceFailure:
                self._log("gateway.record_failed", recorder.request_id, "decision")
                raise ApiError("dependency_unavailable") from None
        reason = decision.reason_code
        if decision.kind is DecisionKind.ALLOW:
            error_code = None
        elif decision.kind is DecisionKind.REVIEW:
            error_code = "approval_required"
        else:
            error_code = _SYSTEM_DENIAL_API_CODE.get(reason, "access_denied")
        try:
            await recorder.decision(decision, error_code=error_code)
        except PersistenceFailure:
            self._log("gateway.record_failed", recorder.request_id, "decision")
            raise ApiError("dependency_unavailable") from None  # no durable decision: never dispatch
        if decision.kind is DecisionKind.ALLOW:
            return
        extra = {"reason_code": external_reason(reason), "explanation": external_explanation(reason)}
        if decision.kind is DecisionKind.REVIEW:
            raise ApiError("approval_required", extra=extra)  # 403: no approval workflow exists yet
        raise ApiError(error_code or "access_denied", extra=extra)

    # ------------------------------------------------------------------ step 11 and 12: dispatch and outcome
    async def _dispatch(
        self, request: Request, principal: AgentPrincipal, recorder: RequestRecorder, route: Route, validated: ValidatedRequest,
        *, authority: Authority | None = None, control: Control | None = None, reservation: ReservationRequest | None = None,
    ) -> Response:
        method = route.endpoint.method
        no_effect = control.no_effect_statuses if control is not None else frozenset()
        try:
            self._check_origin(route)
            url = self._allowed_origin + render_template(route.endpoint.path_template, validated.path_params)
        except (ContextFailure, InvalidPath):
            await self._record_outcome(recorder, "failed_pre_dispatch", reason="destination_not_allowed", error_code="upstream_unavailable",
                                       settlement="release")
            raise ApiError("upstream_unavailable", extra={"execution_status": "failed_pre_dispatch"}) from None
        key = None
        if reservation is not None:
            key = "wk-" + reservation.idempotency_scope[:48]  # stable for the same delegated request and authority
        elif method in MUTATING_METHODS:
            key = derive_idempotency_key(principal.organization_id, principal.agent_id, validated.client_idempotency_key, recorder.request_id)
        customer = authority.subject if authority is not None and authority.delegation.verified else None
        headers = build_upstream_headers(
            service_credential=self._settings.merchanthub_service_credential.get_secret_value(),
            organization_id=principal.organization_id, agent_id=principal.agent_id, request_id=recorder.request_id,
            method=method, has_body=validated.body_bytes is not None, idempotency_key=key, customer_id=customer)
        try:
            response = await self._upstream.request(  # no transaction is open here
                method, url, headers, validated.body_bytes, timeout_seconds=route.service.timeout_ms / 1000,
                max_bytes=MAX_RESPONSE_BYTES)
        except UpstreamNotSent:
            await self._record_outcome(recorder, "failed_pre_dispatch", reason="connection_failed", error_code="upstream_unavailable",
                                       settlement="release")
            raise ApiError("upstream_unavailable", extra={"execution_status": "failed_pre_dispatch"}) from None
        except UpstreamUnknown as exc:
            # Sending began: the operation may have run. The reservation is retained, never released.
            await self._record_outcome(recorder, "unknown", reason=str(exc)[:64], error_code="upstream_timeout", settlement="retain")
            raise ApiError("upstream_timeout", extra={"execution_status": "unknown"}) from None
        except UpstreamInvalid as exc:
            await self._record_outcome(recorder, "confirmed_response", upstream_status=exc.status, reason=exc.reason,
                                       error_code="upstream_invalid_response", settlement="retain")
            raise ApiError("upstream_invalid_response", extra={"execution_status": "confirmed_response"}) from None
        if 200 <= response.status < 300:
            settlement = "consume"
        elif response.status in no_effect:
            settlement = "release"  # the upstream contract guarantees no mutation for these statuses
        else:
            settlement = "retain"
        await self._record_outcome(recorder, "confirmed_response", upstream_status=response.status, settlement=settlement)
        return Response(content=response.body, status_code=response.status, media_type="application/json")

    async def _record_outcome(self, recorder: RequestRecorder, status: str, **kwargs: Any) -> None:
        # On failure here, the reservation (if any) stays `reserved`: retained, never released.
        try:
            await recorder.outcome(status, **kwargs)
        except PersistenceFailure:
            # The durable `dispatching` row remains. Report uncertainty, never "not executed".
            self._log("gateway.record_failed", recorder.request_id, "outcome")
            raise ApiError("outcome_unrecorded", extra={"execution_status": "unknown"}) from None
