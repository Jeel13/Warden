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
from app.gateway.recorder import PersistenceFailure, RequestRecorder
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
    "destination_not_allowed": "dependency_unavailable",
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
    def __init__(self, *, settings: Settings, session_factory: async_sessionmaker[AsyncSession], upstream: UpstreamClient) -> None:
        self._settings = settings
        self._factory = session_factory
        self._upstream = upstream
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
        validated = await self._validate_request(request, route)
        policies, agent_active = await self._load_authorization_inputs(principal, route, recorder)

        base = self._context(principal, route, validated, resource=None, policies=policies, agent_active=agent_active)
        early = evaluate(policies, base)
        if early.kind is DecisionKind.DENY and is_early_final(early.reason_code):
            await self._enforce(recorder, early)  # raises: DENY never dispatches

        resource: Resource | None = None
        if route.endpoint.resource_context is not None:
            try:
                resource = await self._fetch_context(route, validated, principal, recorder.request_id)
            except ContextFailure as failure:
                await self._enforce(recorder, _system_decision(failure.reason_code))
        decision = evaluate(policies, self._context(
            principal, route, validated, resource=resource, policies=policies, agent_active=agent_active))
        await self._enforce(recorder, decision)
        return await self._dispatch(request, principal, recorder, route, validated)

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
    async def _validate_request(self, request: Request, route: Route) -> ValidatedRequest:
        if request.scope.get("query_string"):
            raise Reject("invalid_query", "query_not_supported")  # no operation declares query parameters
        method = request.method
        client_key = None
        if method in MUTATING_METHODS:
            try:
                client_key = parse_client_idempotency_key(request.headers.getlist("idempotency-key"))
            except InvalidIdempotencyKey:
                raise Reject("invalid_request", "idempotency_key") from None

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
        policies: list[Policy], agent_active: bool,
    ) -> AuthorizationContext:
        org = str(principal.organization_id)
        # Hard boundaries come from checks against stored state, never constants.
        organization_ok = all(
            str(value) == org
            for value in (route.service.organization_id, route.endpoint_organization_id, *(p.organization_id for p in policies))
        )
        boundaries = [HardBoundary(BoundaryKind.ORGANIZATION, organization_ok), HardBoundary(BoundaryKind.AGENT_SCOPE, agent_active)]
        delegated = principal.agent_type is AgentType.DELEGATED
        if delegated:
            # No verified delegation exists yet (Specification 06), so the entitlement boundary cannot be satisfied.
            boundaries.append(HardBoundary(BoundaryKind.CUSTOMER_ENTITLEMENT, False))
            delegation = DelegationContext(Applicability.REQUIRED, verified=False, user_id=None, operation_allowed=False)
        else:
            delegation = DelegationContext(Applicability.NOT_APPLICABLE)  # explicitly not applicable, not missing
        return AuthorizationContext(
            principal=Principal(org, str(principal.agent_id), str(principal.credential_id), principal.agent_type.value, None),
            action=Action(str(route.service.id), str(route.endpoint.endpoint_id), route.endpoint.operation_id, route.endpoint.method),
            resource=resource,
            request=RequestData(validated.path_params, {}, validated.body),
            boundaries=tuple(boundaries),
            delegation=delegation,
            task=TaskContext(Applicability.NOT_APPLICABLE),  # no operation is task-bound and no task model exists yet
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
    async def _enforce(self, recorder: RequestRecorder, decision: Decision) -> None:
        """Persist the decision. Returns only for ALLOW (with the dispatch intent durably recorded)."""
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
        self, request: Request, principal: AgentPrincipal, recorder: RequestRecorder, route: Route, validated: ValidatedRequest
    ) -> Response:
        method = route.endpoint.method
        try:
            self._check_origin(route)
            url = self._allowed_origin + render_template(route.endpoint.path_template, validated.path_params)
        except (ContextFailure, InvalidPath):
            await self._record_outcome(recorder, "failed_pre_dispatch", reason="destination_not_allowed", error_code="upstream_unavailable")
            raise ApiError("upstream_unavailable", extra={"execution_status": "failed_pre_dispatch"}) from None
        key = None
        if method in MUTATING_METHODS:
            key = derive_idempotency_key(principal.organization_id, principal.agent_id, validated.client_idempotency_key, recorder.request_id)
        headers = build_upstream_headers(
            service_credential=self._settings.merchanthub_service_credential.get_secret_value(),
            organization_id=principal.organization_id, agent_id=principal.agent_id, request_id=recorder.request_id,
            method=method, has_body=validated.body_bytes is not None, idempotency_key=key)
        try:
            response = await self._upstream.request(  # no transaction is open here
                method, url, headers, validated.body_bytes, timeout_seconds=route.service.timeout_ms / 1000,
                max_bytes=MAX_RESPONSE_BYTES)
        except UpstreamNotSent:
            await self._record_outcome(recorder, "failed_pre_dispatch", reason="connection_failed", error_code="upstream_unavailable")
            raise ApiError("upstream_unavailable", extra={"execution_status": "failed_pre_dispatch"}) from None
        except UpstreamUnknown as exc:
            await self._record_outcome(recorder, "unknown", reason=str(exc)[:64], error_code="upstream_timeout")
            raise ApiError("upstream_timeout", extra={"execution_status": "unknown"}) from None
        except UpstreamInvalid as exc:
            await self._record_outcome(recorder, "confirmed_response", upstream_status=exc.status, reason=exc.reason,
                                       error_code="upstream_invalid_response")
            raise ApiError("upstream_invalid_response", extra={"execution_status": "confirmed_response"}) from None
        await self._record_outcome(recorder, "confirmed_response", upstream_status=response.status)
        return Response(content=response.body, status_code=response.status, media_type="application/json")

    async def _record_outcome(self, recorder: RequestRecorder, status: str, **kwargs: Any) -> None:
        try:
            await recorder.outcome(status, **kwargs)
        except PersistenceFailure:
            # The durable `dispatching` row remains. Report uncertainty, never "not executed".
            self._log("gateway.record_failed", recorder.request_id, "outcome")
            raise ApiError("outcome_unrecorded", extra={"execution_status": "unknown"}) from None
