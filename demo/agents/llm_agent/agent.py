"""A minimal, bounded tool-calling loop. The model proposes tool calls; the executor runs them through Warden."""
from dataclasses import dataclass, field
from llm_agent.provider import ProviderError, Reply
from llm_agent.tools import TOOL_SPECS, Executor

MAX_MODEL_CALLS = 6
MAX_TOOL_CALLS = 8
MAX_HISTORY = 40

SYSTEM_PROMPT = """You are Shopping Assistant, a customer-support agent for the MerchantHub store.
You act for one signed-in customer through tools. Every tool call is checked by Warden, an authorization gateway.
Warden, not you, decides what is allowed. Rules:
- Use tools to get facts. Never invent order details, amounts or outcomes.
- If a tool result says "denied", that is final. Explain it plainly. Never try another way to achieve the same thing.
- If it says "review", a human administrator must approve it. Say it is pending; nothing has happened yet.
- If it says "unknown", the action may or may not have happened. Say so and do not repeat it.
- Amounts are in US cents: $25.00 is 2500. Order IDs are numbers such as 1042.
- Be brief."""


@dataclass
class Turn:
    answer: str
    tool_calls: int
    model_calls: int
    stopped: str | None = None
    events: list = field(default_factory=list)


class Agent:
    def __init__(self, provider, executor: Executor, on_tool=None) -> None:
        self._provider, self._executor, self._on_tool = provider, executor, on_tool
        self.history: list[dict] = []

    def ask(self, text: str) -> Turn:
        self.history.append({"role": "user", "content": text[:2000]})
        tool_calls = 0
        for model_calls in range(1, MAX_MODEL_CALLS + 1):
            try:
                reply: Reply = self._provider.chat([{"role": "system", "content": SYSTEM_PROMPT}, *self.history[-MAX_HISTORY:]], TOOL_SPECS)
            except ProviderError as e:
                return Turn(f"(model unavailable: {e})", tool_calls, model_calls, "provider_error")
            if not reply.tool_calls:
                self.history.append({"role": "assistant", "content": reply.content})
                return Turn(reply.content, tool_calls, model_calls)
            self.history.append({"role": "assistant", "content": reply.content, "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": _json(c.arguments)}} for c in reply.tool_calls]})
            for call in reply.tool_calls:
                if tool_calls >= MAX_TOOL_CALLS:
                    result = '{"outcome":"invalid","error":"tool call limit reached for this turn"}'
                else:
                    tool_calls += 1
                    outcome = self._executor.run(call.name, call.arguments)
                    if self._on_tool:
                        self._on_tool(call.name, call.arguments, outcome)
                    result = outcome.for_model()
                self.history.append({"role": "tool", "tool_call_id": call.id, "content": result})
        self.history.append({"role": "assistant", "content": "(stopped: model call limit reached)"})
        return Turn("(stopped: model call limit reached)", tool_calls, MAX_MODEL_CALLS, "model_call_limit")


def _json(value) -> str:
    import json
    return json.dumps(value, separators=(",", ":"))
