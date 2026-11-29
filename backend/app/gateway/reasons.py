"""Gateway-level decision reasons and the mapping to what callers see. Pure."""

from app.policies.evaluator import EXPLANATIONS as EVALUATOR_EXPLANATIONS

GATEWAY_EXPLANATIONS = {
    "policy_unavailable": "Authorization policies could not be loaded, so the request was denied.",
    "context_unavailable": "The resource context could not be obtained, so the request was denied.",
    "context_invalid": "The resource context was not valid, so the request was denied.",
    "destination_not_allowed": "The upstream destination is not allowed, so the request was denied.",
    "resource_unavailable": EVALUATOR_EXPLANATIONS["no_matching_allow"],
    "resource_not_owned": EVALUATOR_EXPLANATIONS["no_matching_allow"],
    "entitlement_unavailable": "Current customer entitlements could not be verified, so the request was denied.",
    "budget_unavailable": "No budget is available for this operation.",
    "budget_exceeded": "The request exceeds the remaining budget.",
    "amount_limit_exceeded": "The amount exceeds the per-operation limit.",
    "task_operations_exhausted": "The task has no remaining operations of this kind.",
    "authority_changed": "The delegation or task changed before execution, so the request was denied.",
}
EXPLANATIONS = {**EVALUATOR_EXPLANATIONS, **GATEWAY_EXPLANATIONS}

# Reasons that do not depend on the resource. A denial for one of them before context retrieval equals the
# final denial, so the gateway may stop early. Anything else could change once the resource is known.
EARLY_FINAL_EXACT = frozenset({"invalid_context", "no_applicable_policy"})
EARLY_FINAL_PREFIXES = ("boundary_", "delegation_", "task_")


def is_early_final(reason_code: str) -> bool:
    return reason_code in EARLY_FINAL_EXACT or reason_code.startswith(EARLY_FINAL_PREFIXES)


def external_reason(reason_code: str) -> str:
    """A missing resource looks exactly like an unauthorized one, so existence is not an oracle."""
    return "no_matching_allow" if reason_code in ("resource_unavailable", "resource_not_owned") else reason_code


def external_explanation(reason_code: str) -> str:
    return EXPLANATIONS[external_reason(reason_code)]
