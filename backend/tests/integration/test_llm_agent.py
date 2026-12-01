"""The optional LLM Shopping Assistant (demo/agents/llm_agent) against a real Warden and a real MerchantHub on the
isolated database. The model is a scripted stand-in (no inference happens here): these tests verify the adapter,
the executor and the loop, not a model's behavior."""
import asyncio
import http.server
import json
import sys
import threading
import uuid
import pytest
from sqlalchemy import text
from tests.integration.delegation_support import approve as customer_approve, customer_login
from tests.integration.conftest import issue_credential
from tests.integration.test_delegation_e2e import app, warden  # noqa: F401  (fixtures)

sys.path.insert(0, "/demo")
from llm_agent.agent import MAX_MODEL_CALLS, MAX_TOOL_CALLS, Agent  # noqa: E402
from llm_agent.provider import OpenAICompatible, ProviderError, Reply, ToolCall, parse_reply  # noqa: E402
from llm_agent.session import complete_delegation, request_delegation  # noqa: E402
from llm_agent.tools import TOOL_SPECS, Executor, classify, sanitize  # noqa: E402

pytestmark = pytest.mark.integration


class ScriptedProvider:
    """Returns canned replies and records every request the agent would send to a model."""
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []

    def chat(self, messages, tools):
        self.requests.append(json.dumps({"messages": messages, "tools": tools}))
        return self.replies.pop(0) if self.replies else Reply("done")


def calls(*specs):
    return Reply("", [ToolCall(f"c{i}", name, args) for i, (name, args) in enumerate(specs)])


@pytest.fixture
async def session(warden, app, hub):
    url, tenant = warden
    await hub.sql("update orders set total_cents = 100000 where id = 1042")
    agents = (await tenant.client.get("/api/v1/agents?limit=100")).json()
    assistant = next(a for a in agents if a["name"] == "Shopping Assistant")
    bootstrap = (await issue_credential(tenant, assistant["id"]))["token"]
    req = await asyncio.to_thread(request_delegation, url, bootstrap)
    _, customer = await customer_login(app, req["id"], "customer_001", hub.passwords["customer_001"])
    assert (await customer_approve(customer, req["id"])).status_code == 200
    delegated = await asyncio.to_thread(complete_delegation, url, bootstrap, req["id"], 10, 0.1)
    executor = Executor(url, delegated["token"], session_id=uuid.uuid4().hex)
    return url, tenant, executor, {"bootstrap": bootstrap, "delegated": delegated["token"]}


async def run(agent, text_):
    return await asyncio.to_thread(agent.ask, text_)


async def test_reads_and_denials_are_reported_as_warden_decided(session, hub):
    url, tenant, executor, _ = session
    provider = ScriptedProvider([calls(("get_order", {"order_id": "1042"}), ("get_order", {"order_id": "2045"}),
                                       ("get_revenue_report", {}), ("delete_order", {"order_id": "1042"}), ("list_products", {})),
                                 Reply("Here is what I found.")])
    turn = await run(Agent(provider, executor), "Show my order 1042, order 2045, revenue, then delete 1042")
    kinds = [o.kind for _, _, o in executor.log]
    assert kinds == ["allowed", "denied", "denied", "denied", "allowed"] and turn.answer == "Here is what I found."
    assert executor.log[0][2].data["result"]["customer_id"] == "customer_001"
    denied = [json.loads(m["content"]) for m in json.loads(provider.requests[-1])["messages"] if m["role"] == "tool"][1]
    assert denied["outcome"] == "denied" and "do not retry or work around it" in denied["guidance"]
    assert (await hub.sql("select status from orders where id = 1042"))[0][0] != "deleted"


async def test_refund_review_approval_and_idempotent_repeats(session, hub, engine):
    url, tenant, executor, _ = session
    provider = ScriptedProvider([calls(("refund_order", {"order_id": "1042", "amount_cents": 2500})), Reply("Refunded $25."),
                                 calls(("refund_order", {"order_id": "1042", "amount_cents": 7500})), Reply("Pending review."),
                                 calls(("refund_order", {"order_id": "1042", "amount_cents": 7500})), Reply("Still pending.")])
    agent = Agent(provider, executor)
    await run(agent, "refund 25 dollars on 1042")
    await run(agent, "refund 75 dollars on 1042")
    await run(agent, "refund 75 dollars on 1042 again")
    first, review, repeat = (o for _, _, o in executor.log)
    assert first.kind == "allowed" and review.kind == "review" and repeat.kind == "review"
    assert review.data["approval_id"] == repeat.data["approval_id"]  # the stable key found the same approval
    approval_id = review.data["approval_id"]
    assert (await asyncio.to_thread(executor.approval_status, approval_id)).data["approval"]["status"] == "pending"
    decided = await tenant.post(f"/api/v1/approvals/{approval_id}/approve", {})
    assert decided.json()["status"] == "executed"
    assert (await asyncio.to_thread(executor.approval_status, approval_id)).data["approval"]["status"] == "executed"
    after = await asyncio.to_thread(executor.run, "refund_order", {"order_id": "1042", "amount_cents": 7500})
    assert after.kind == "duplicate"  # never executed twice
    refunds = await hub.sql("select amount_cents from refunds where order_id = 1042 order by created_at")
    assert [r[0] for r in refunds] == [2500, 7500]
    async with engine.connect() as c:
        approvals = (await c.execute(text("select count(*) from approvals where organization_id = :o"), {"o": tenant.org_id})).scalar_one()
    assert approvals == 1


async def test_credentials_never_reach_the_model(session, hub):
    url, tenant, executor, tokens = session
    provider = ScriptedProvider([calls(("refund_order", {"order_id": "1042", "amount_cents": 7500}), ("get_order", {"order_id": "1042"}),
                                       ("delete_order", {"order_id": "1042"})), Reply("ok")])
    await run(Agent(provider, executor), "refund 75 on 1042")
    secrets = [tokens["bootstrap"], tokens["delegated"], *(t["token"] for t in executor._tasks.values())]
    assert len(secrets) == 3
    everything = "".join(provider.requests) + json.dumps(TOOL_SPECS)
    for secret in secrets:
        assert secret not in everything and secret[:12] not in everything
    assert "wda_" not in everything and "wdc_" not in everything and "Bearer" not in everything


async def test_invalid_arguments_are_rejected_locally(session, hub):
    url, tenant, executor, _ = session
    for name, args in (("refund_order", {"order_id": "1042", "amount_cents": "lots"}), ("refund_order", {"order_id": "1042", "amount_cents": 0}),
                       ("refund_order", {"order_id": "../2045", "amount_cents": 100}), ("get_order", {"order_id": "1042/refund"}),
                       ("transfer_funds", {}), ("get_order", {"_unparseable": True})):
        assert (await asyncio.to_thread(executor.run, name, args)).kind == "invalid"
    assert await hub.sql("select count(*) from refunds") == [(0,)]


async def test_an_unknown_outcome_is_reported_and_never_retried(session, hub, engine):
    url, tenant, executor, _ = session
    await hub.sql("create or replace function t_block() returns trigger language plpgsql as $$ begin raise exception 'blocked'; end $$")
    await hub.sql("create trigger t_block before insert on refunds for each row execute function t_block()")  # MerchantHub answers 500
    try:
        provider = ScriptedProvider([calls(("refund_order", {"order_id": "1042", "amount_cents": 2500})), Reply("uncertain"),
                                     calls(("refund_order", {"order_id": "1042", "amount_cents": 2500})), Reply("still uncertain")])
        agent = Agent(provider, executor)
        await run(agent, "refund 25 on 1042")
        await run(agent, "try again")
    finally:
        await hub.sql("drop trigger t_block on refunds")
        await hub.sql("drop function t_block()")
    first, second = (o for _, _, o in executor.log)
    assert first.kind == "unknown" and "Do not retry" in first.for_model()
    assert second.kind == "duplicate"  # the same logical refund is not sent again
    async with engine.connect() as c:
        dispatched = (await c.execute(text("select count(*) from api_requests where organization_id = :o and operation_id = 'orders.refund' "
                                           "and execution_status <> 'not_dispatched'"), {"o": tenant.org_id})).scalar_one()
    assert dispatched == 1


async def test_the_loop_is_bounded(session):
    url, tenant, executor, _ = session
    provider = ScriptedProvider([calls(*[("list_products", {})] * 5) for _ in range(20)])
    turn = await run(Agent(provider, executor), "loop forever")
    assert turn.stopped == "model_call_limit" and turn.model_calls == MAX_MODEL_CALLS and turn.tool_calls == MAX_TOOL_CALLS
    assert len(provider.requests) == MAX_MODEL_CALLS


def test_classification_and_sanitization():
    assert classify("POST", None, {}, True).kind == "unknown"
    assert classify("POST", None, {}, False).kind == "not_sent"
    assert classify("POST", 504, {"error": {"code": "upstream_timeout", "execution_status": "unknown"}}, True).kind == "unknown"
    assert classify("POST", 502, {"error": {"code": "upstream_unavailable", "execution_status": "failed_pre_dispatch"}}, True).kind == "not_sent"
    assert classify("GET", 403, {"error": {"code": "access_denied", "reason_code": "no_matching_allow"}}, True).data == {"reason_code": "no_matching_allow"}
    assert classify("POST", 202, {"approval_id": "a", "status": "pending"}, True).kind == "review"
    assert sanitize({"token": "wda_x", "api_key": 1, "nested": {"password": "p", "ok": 1}}) == {"nested": {"ok": 1}}
    with pytest.raises(ValueError):
        Executor("http://user:pw@backend:8000", "t", "s")
    with pytest.raises(ValueError):
        Executor("file:///etc/passwd", "t", "s")


def test_provider_parsing():
    reply = parse_reply({"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "x", "function": {"name": "get_order", "arguments": '{"order_id": "1042"}'}},
        {"function": {"name": "list_products", "arguments": {}}},
        {"id": "z", "function": {"name": "refund_order", "arguments": "{not json"}}]}}]})
    assert [(c.name, c.arguments) for c in reply.tool_calls] == [("get_order", {"order_id": "1042"}), ("list_products", {}),
                                                                 ("refund_order", {"_unparseable": True})]
    for bad in ({}, {"choices": []}, {"choices": [{"message": {"tool_calls": [{"function": {}}]}}]}):
        with pytest.raises(ProviderError):
            parse_reply(bad)


def test_the_adapter_speaks_openai_compatible_tool_calling():
    seen = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"], seen["auth"] = self.path, self.headers.get("Authorization")
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            out = json.dumps({"choices": [{"message": {"content": "", "tool_calls": [
                {"id": "1", "type": "function", "function": {"name": "list_products", "arguments": "{}"}}]}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    provider = OpenAICompatible(f"http://127.0.0.1:{server.server_port}/v1", "test-model", api_key="provider-key")
    reply = provider.chat([{"role": "user", "content": "hi"}], TOOL_SPECS)
    server.server_close()
    assert seen["path"] == "/v1/chat/completions" and seen["auth"] == "Bearer provider-key"
    assert seen["body"]["model"] == "test-model" and seen["body"]["tool_choice"] == "auto" and len(seen["body"]["tools"]) == 6
    assert [c.name for c in reply.tool_calls] == ["list_products"]
    with pytest.raises(ProviderError):
        OpenAICompatible("http://127.0.0.1:9/v1", "m", timeout=2).chat([], TOOL_SPECS)


# ------------------------------------------------------------------ authoritative status, independent of model text
from llm_agent.cli import render_turn  # noqa: E402
from llm_agent.tools import Outcome  # noqa: E402


def test_authoritative_lines_come_only_from_warden_fields():
    cases = [
        (Outcome("allowed", 201, {}, "POST", "r1"), "EXECUTED (HTTP 201) request r1"),
        (Outcome("allowed", 200, {}, "GET", "r2"), "ALLOWED (HTTP 200) request r2"),
        (Outcome("review", 202, {"approval_id": "a1"}, "POST", "r3"), "PENDING APPROVAL a1: not executed yet (HTTP 202) request r3"),
        (Outcome("denied", 403, {"reason_code": "no_matching_allow"}, "GET", "r4"), "DENIED no_matching_allow: not executed (HTTP 403) request r4"),
        (Outcome("unknown", 504, {"reason_code": "upstream_timeout"}, "POST", "r5"), "UNKNOWN OUTCOME: may have executed; not retried (HTTP 504) request r5"),
        (Outcome("unknown", None, {}, "POST"), "UNKNOWN OUTCOME: may have executed; not retried (HTTP no response)"),
        (Outcome("not_sent", 502, {}, "POST", "r6"), "NOT SENT: nothing executed (HTTP 502) request r6"),
        (Outcome("refused", 409, {"reason_code": "refund_exceeds_balance"}, "POST", "r7"), "REFUSED BY THE STORE refund_exceeds_balance: no effect (HTTP 409) request r7"),
        (Outcome("duplicate", 409, {"reason_code": "duplicate_request"}, "POST", "r8"), "DUPLICATE duplicate_request: not executed again (HTTP 409) request r8"),
        (Outcome("invalid", None, {"error": "x"}), "INVALID: rejected locally, nothing sent"),
    ]
    for outcome, expected in cases:
        assert outcome.authoritative() == expected
    assert "r1" not in Outcome("allowed", 201, {}, "POST", "r1").for_model()  # the operator's reference, not the model's


async def test_the_operator_sees_warden_outcomes_even_when_the_model_misreports(session, hub, engine):
    url, tenant, executor, _ = session
    provider = ScriptedProvider([calls(("refund_order", {"order_id": "1042", "amount_cents": 2500}),
                                       ("refund_order", {"order_id": "1042", "amount_cents": 7500}),
                                       ("get_order", {"order_id": "2045"})),
                                 Reply("Everything is pending approval.")])  # deliberately wrong
    turn = await run(Agent(provider, executor), "refund 25 and 75 on 1042 and show 2045")
    outcomes = [(name, o) for name, _, o in executor.log]
    rendered = render_turn(turn.answer, outcomes)
    assert "assistant (model output, not authoritative)> Everything is pending approval." in rendered
    assert "refund_order: EXECUTED (HTTP 201)" in rendered
    assert "refund_order: PENDING APPROVAL" in rendered and "get_order: DENIED no_matching_allow: not executed (HTTP 403)" in rendered
    async with engine.connect() as c:
        for _, o in outcomes:  # every reference is Warden's own record of that call
            row = (await c.execute(text("select decision, execution_status from api_requests where id = cast(:i as uuid)"),
                                   {"i": o.request_id})).one()
            assert row.decision == {"allowed": "ALLOW", "review": "REVIEW", "denied": "DENY"}[o.kind]
    assert not any(o.request_id in "".join(provider.requests) for _, o in outcomes)  # never shown to the model
