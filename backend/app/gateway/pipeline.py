"""The gateway enforcement pipeline.

Authenticate, record, validate the raw path, resolve, validate the request, load policies, compute hard
boundaries, retrieve trusted context, evaluate, persist the decision, and only then dispatch. Each step
is a method so later specifications (delegation, task reservation, approval execution) can reuse the
sequence. The pipeline calls the existing authenticator, resolver, loader and evaluator.

No database transaction is open while an HTTP call is in flight. Every failure before a persisted ALLOW
means no business operation was sent."""

import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import Request, Response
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
    Authority, Control, budget_problem, idempotency_scope, load_authority, load_control, request_hash,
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
from app.policies.evaluator import evaluate
from app.policies.service import load_policies
from app.policies.strictjson import StrictJsonError, loads_strict
from app.services.lookup import Route, resolve_route
from app.services.paths import InvalidPath, param_names, parse_template, render_template
from app.services.resolver import ResolutionError

security_log = logging.getLogger("warden.security")
MAX_REQUEST_BODY_BYTES = 8 * 1024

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
        validated = await self._validate_request(request, route, control, principal)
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
            early = evaluate(policies, context(None, entitlement_ok))
            if early.kind is DecisionKind.DENY and is_early_final(early.reason_code):
                await self._enforce(recorder, early)

        resource: Resource | None = None
        if route.endpoint.resource_context is not None:
            try:
                resource = await self._fetch_context(route, validated, principal, recorder.request_id)
            except ContextFailure as failure:
                await self._enforce(recorder, _system_decision(failure.reason_code))
            if authority is not None and authority.subject is not None and resource.owner_id != authority.subject:
                await self._enforce(recorder, _system_decision("resource_not_owned"))  # looks like no_matching_allow externally
        decision = evaluate(policies, context(resource, entitlement_ok))

        reservation = None
        if decision.kind is not DecisionKind.DENY and authority is not None and control is not None and control.budget_field:
            reservation = await self._budget_check(principal, recorder, route, validated, authority, control)
        await self._enforce(recorder, decision, reservation if decision.kind is DecisionKind.ALLOW else None)
        return await self._dispatch(request, principal, recorder, route, validated, authority=authority, control=control,
                                    reservation=reservation)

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
            existing = await session.scalar(select(BudgetReservation).where(BudgetReservation.idempotency_scope == scope))
        if existing is not None:
            raise Reject("duplicate_request" if existing.request_hash == digest else "idempotency_key_conflict", "idempotency")
        problem = budget_problem(amount, authority.delegation_budget, needs_operations=False)
        if problem is None and (control.requires_task or authority.task_budget is not None):
            problem = budget_problem(amount, authority.task_budget, needs_operations=True)
        if problem is not None:
            await self._enforce(recorder, _system_decision(problem))
        return ReservationRequest(authority.delegation_id, authority.task_grant_id, amount, scope, digest)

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
