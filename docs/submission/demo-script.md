# Demo script (target 2:55; the published video must be under 3:00)

> Check the competition's rules (length, format, required content) before recording. The plan leaves 5 seconds of margin under three minutes.

**Before recording:**
```sh
demo/stack.sh reset                 # type warden-demo; fresh data, so every scenario can run
demo/stack.sh status                # backend ready
# optional LLM segment (download about 10 GB the first time; CPU answers take tens of seconds, so pre-record or trim):
docker compose -p warden-demo -f docker-compose.yml -f docker-compose.demo.yml --profile llm up -d ollama
docker compose -p warden-demo -f docker-compose.yml -f docker-compose.demo.yml --profile llm exec ollama ollama pull qwen2.5:3b
```
1. Window 1: sign in to <https://127.0.0.1:28443>.
2. Window 2: a terminal in the repository, ready to run `demo/stack.sh demo --approve-in-dashboard`.

Hide the `.env` file and any terminal that shows passwords or tokens. The guided demo prints none.

Everything shown is the real system. No results are mocked.

| Time | Screen | Narration (suggested) |
|---|---|---|
| 0:00–0:15 | README architecture diagram | "AI agents are starting to act for customers. Warden is the authorization gateway between them and your API: the agent never holds your credentials, and every action is checked, bounded and recorded." |
| 0:15–0:35 | Terminal: `demo/stack.sh demo --approve-in-dashboard`, scenarios 1–2 | "Inventory Scout, an independent agent, can read inventory. Asking for revenue: denied by default, nothing sent upstream." |
| 0:35–1:00 | Scenarios 3–5 scroll by; consent page in the browser if shown | "Shopping Assistant acts for a customer only after she signs in with the store and approves an exact scope. It can read her order, but another customer's order is indistinguishable from one that doesn't exist." |
| 1:00–1:20 | Scenarios 6–7; dashboard Approvals shows a pending item | "Inside a short-lived task, a $25 refund goes through. $75 matches a review rule: Warden stores the exact request and returns 'pending', with no money reserved yet." |
| 1:20–1:45 | Dashboard: open the approval, show the amount and the revalidation note, click **Approve and execute** | "The administrator approves this exact request. Warden re-checks the agent, consent, task, policies, ownership and budget, reserves atomically and executes it once." |
| 1:45–2:10 | Inspector for the execution record: stages, evidence, consumed reservation | "The request inspector shows every stage that ran, which policy rule matched, the reservation and the upstream result. Missing evidence is never shown as passed." |
| 2:10–2:30 | Terminal: scenarios 10–12 | "A refund above the task's limit is denied at the budget stage. The customer revokes access, and the very next request with those credentials is refused." |
| 2:30–2:50 | Optional: the LLM agent terminal (`demo/stack.sh agent`, real local model), with the `[warden]` lines visible; or the Overview | "Here a real LLM agent chooses tools, but Warden decides. The `[warden]` lines are Warden's own recorded results (executed, pending approval, denied), shown separately from the model's text, and the model never sees its credentials." Without the LLM, show the Overview: "Live counts, with approval executions counted separately." |
| 2:50–2:55 | README | "Warden: constrained, revocable, auditable authority for AI agents. Built with Kiro in nine specifications." |

**Do not claim:**
- production readiness;
- tamper-proof auditing;
- exactly-once execution;
- that scripted agents are autonomous;
- a live LLM run unless it is actually shown.
