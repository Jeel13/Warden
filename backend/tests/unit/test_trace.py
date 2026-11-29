"""The authorization trace records only what the pipeline reached and never invents a pass."""
import pytest
from app.gateway.trace import STAGES, Trace, explain, stage_for_reason


def statuses(stored):
    return {s["stage"]: s["status"] for s in explain(stored)["stages"]}


@pytest.mark.parametrize("reason,stage", [
    ("boundary_organization", "organization"), ("service_not_found", "resolution"), ("body:amount_cents", "validation"),
    ("idempotency_key_missing", "validation"), ("delegation_scope", "delegation"),
    ("boundary_customer_entitlement", "entitlement"), ("resource_not_owned", "resource"), ("task_scope", "task"),
    ("explicit_deny", "policy"), ("no_matching_allow", "policy"), ("budget_exceeded", "budget"),
    ("task_operations_exhausted", "budget"), ("idempotency", "budget"), ("policy_changed", "approval"),
    ("boundary_agent_scope", "authentication"),
])
def test_reason_codes_map_to_one_stage(reason, stage):
    assert stage_for_reason(reason) == stage


def test_unmapped_reasons_fail_the_stage_in_progress():
    t = Trace()
    t.mark("authentication", "passed")
    t.at("resolution")
    t.fail("dot_segment")  # a raw-path reason
    assert statuses(t.value())["resolution"] == "failed"


def test_a_failure_removes_later_marks_but_keeps_applicability():
    t = Trace()
    for stage in ("authentication", "organization", "resolution", "validation"):
        t.mark(stage, "passed")
    t.mark("task", "not_applicable")
    t.mark("dispatch", "unknown")  # an intent that was rolled back
    t.fail("budget_exceeded")
    s = statuses(t.value())
    assert s["budget"] == "failed" and s["task"] == "not_applicable" and s["dispatch"] == "not_reached"
    assert s["policy"] == "unknown"  # not recorded before the failure: never shown as passed


def test_explain_marks_after_a_stopping_point_as_not_reached():
    t = Trace()
    t.mark("authentication", "passed")
    t.mark("policy", "review")
    t.mark("approval", "pending")
    s = statuses(t.value())
    assert s["organization"] == "unknown" and s["dispatch"] == "not_reached" and s["approval"] == "pending"


def test_historical_rows_have_no_trace():
    assert explain(None) == {"available": False, "stages": []}
    assert explain({"v": 1}) == {"available": False, "stages": []}


def test_unknown_stage_names_and_statuses_are_ignored():
    s = statuses({"v": 1, "stages": {"authentication": "passed", "bogus": "passed", "policy": "great"}})
    assert set(s) == set(STAGES) and s["policy"] == "unknown"


def test_the_stored_form_is_bounded():
    t = Trace()
    for stage in STAGES:
        t.mark(stage, "passed")
    value = t.value()
    assert list(value["stages"]) == list(STAGES) and len(str(value)) < 400
