"""Terminal chat for the LLM Shopping Assistant.

  WARDEN_URL           Warden backend origin (gateway and agent APIs), e.g. http://backend:8000
  WARDEN_AGENT_TOKEN   a bootstrap credential for "Shopping Assistant", issued by an administrator (never printed)
  LLM_BASE_URL         OpenAI-compatible endpoint, default http://ollama:11434/v1 (local Ollama)
  LLM_MODEL            default qwen2.5:3b
  LLM_API_KEY          optional, for a hosted provider
Commands in the chat: /approvals (check pending approvals), /quit."""
import argparse
import os
import sys
import uuid
from llm_agent.agent import Agent
from llm_agent.provider import OpenAICompatible
from llm_agent.session import SessionError, complete_delegation, request_delegation
from llm_agent.tools import Executor


def show_tool(name, args, outcome):
    """Printed as each tool call completes: the model's chosen call, then Warden's authoritative result."""
    print(f"  [tool]   {name}({', '.join(f'{k}={v!r}' for k, v in args.items())})", flush=True)
    print(f"  [warden] {outcome.authoritative()}", flush=True)


def render_turn(answer: str, outcomes: list) -> str:
    """The model's text is labelled as such. Warden's record of the turn is listed separately, from structured
    responses only, so a wrong explanation by the model can never hide what actually happened."""
    lines = [f"assistant (model output, not authoritative)> {answer}"]
    if outcomes:
        lines.append("  Warden record for this turn:")
        lines += [f"    - {name}: {outcome.authoritative()}" for name, outcome in outcomes]
    return "\n".join(lines)


def check_approvals(executor: Executor) -> None:
    if not executor.approvals:
        print("  no approvals requested in this session")
    for approval_id in executor.approvals:
        a = executor.approval_status(approval_id).data.get("approval", {})
        reason = f" ({a['status_reason']})" if a.get("status_reason") else ""
        print(f"  [approval] {approval_id}: {a.get('status')}{reason}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="LLM-powered Shopping Assistant (acts only through Warden)")
    parser.add_argument("--prompt", action="append", help="run these messages non-interactively, then exit")
    parser.add_argument("--consent-wait", type=float, default=600, help="seconds to wait for the customer's consent")
    args = parser.parse_args(argv)
    warden = os.environ.get("WARDEN_URL", "http://backend:8000")
    bootstrap = os.environ.get("WARDEN_AGENT_TOKEN")
    if not bootstrap:
        print("WARDEN_AGENT_TOKEN is required (a bootstrap credential issued in the dashboard)", file=sys.stderr)
        return 2
    provider = OpenAICompatible(os.environ.get("LLM_BASE_URL", "http://ollama:11434/v1"), os.environ.get("LLM_MODEL", "qwen2.5:3b"),
                                os.environ.get("LLM_API_KEY") or None)
    try:
        req = request_delegation(warden, bootstrap)
        print(f"Ask the customer to review and approve access:\n  {req['consent_url']}\nWaiting for consent…", flush=True)
        delegated = complete_delegation(warden, bootstrap, req["id"], wait_seconds=args.consent_wait)
    except SessionError as e:
        print(f"cannot start: {e}", file=sys.stderr)
        return 1
    print("Consent received. Delegated access is active.\n")
    executor = Executor(warden, delegated["token"], session_id=uuid.uuid4().hex)
    agent = Agent(provider, executor, on_tool=show_tool)
    messages = iter(args.prompt) if args.prompt else None
    while True:
        if messages is not None:
            text = next(messages, None)
            if text is None:
                break
            print(f"you> {text}")
        else:
            try:
                text = input("you> ").strip()
            except EOFError:
                break
        if not text:
            continue
        if text == "/quit":
            break
        if text == "/approvals":
            check_approvals(executor)
            continue
        before = len(executor.log)
        turn = agent.ask(text)
        outcomes = [(name, outcome) for name, _, outcome in executor.log[before:]]
        print(render_turn(turn.answer, outcomes))
        print(f"  ({turn.model_calls} model calls, {turn.tool_calls} tool calls"
              f"{f', stopped: {turn.stopped}' if turn.stopped else ''})\n", flush=True)
    if executor.approvals:
        check_approvals(executor)
    print("session ended")
    return 0


if __name__ == "__main__":
    sys.exit(main())
