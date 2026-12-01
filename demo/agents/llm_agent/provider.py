"""One adapter for OpenAI-compatible chat completions with native tool calling (Ollama, vLLM, hosted APIs)."""
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

MAX_ARGUMENT_BYTES = 2048


class ProviderError(Exception):
    """The model endpoint failed or answered something unusable. Never contains credentials."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class Reply:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)


def parse_reply(payload: dict) -> Reply:
    try:
        message = payload["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise ProviderError("malformed completion") from None
    calls = []
    for i, raw in enumerate(message.get("tool_calls") or []):
        fn = raw.get("function") or {}
        name, args = fn.get("name"), fn.get("arguments", {})
        if not isinstance(name, str) or not name:
            raise ProviderError("tool call without a name")
        if isinstance(args, str):
            if len(args.encode()) > MAX_ARGUMENT_BYTES:
                raise ProviderError("tool arguments too large")
            try:
                args = json.loads(args) if args.strip() else {}
            except json.JSONDecodeError:
                args = {"_unparseable": True}
        if not isinstance(args, dict):
            args = {"_unparseable": True}
        calls.append(ToolCall(str(raw.get("id") or f"call_{i}"), name, args))
    return Reply(str(message.get("content") or ""), calls)


class OpenAICompatible:
    def __init__(self, base_url: str, model: str, api_key: str | None = None, timeout: float = 180.0) -> None:
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model, self._key, self._timeout = model, api_key, timeout

    def chat(self, messages: list[dict], tools: list[dict]) -> Reply:
        body = json.dumps({"model": self._model, "messages": messages, "tools": tools, "tool_choice": "auto",
                           "temperature": 0, "stream": False}).encode()
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"  # the provider key, never a Warden credential
        try:
            with urllib.request.urlopen(urllib.request.Request(self._url, body, headers, method="POST"), timeout=self._timeout) as r:
                return parse_reply(json.loads(r.read()))
        except urllib.error.HTTPError as e:
            raise ProviderError(f"model endpoint answered {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ProviderError("model endpoint unreachable") from None
        except json.JSONDecodeError:
            raise ProviderError("model endpoint returned invalid JSON") from None
