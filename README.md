# Warden

**An authorization gateway that lets external AI agents use your existing REST API with constrained, revocable, auditable authority.**

Warden sits between AI agents and a SaaS provider's API. Agents never hold the provider's credentials. Every request is authenticated, resolved against a registry of allowed endpoints, checked against trusted resource ownership, customer consent, short-lived task grants, atomic budgets and deterministic policies, and recorded, before anything reaches the business operation. Risky operations wait for a human. MerchantHub, a fictional e-commerce API with simulated refunds, is the demonstration upstream.

> Status: a complete, tested hackathon MVP for local evaluation. It is **not production ready** (see [Limitations](#known-limitations)).

## The problem
AI agents are starting to act on customers' behalf: reading orders, issuing refunds, changing accounts. Exposing an API to them usually means one of two bad options:
- hand the agent a broad API key;
- build bespoke authorization logic into every endpoint.

Neither answers the important questions:
- On whose behalf is this agent acting, and did that person consent?
- Is this particular order theirs?
- How much may it refund, and how many times?
- Who approves the risky cases?
- What happens when the upstream call times out halfway?

## What Warden does
- **Agent identity.** Agents are registered as *independent* (organization authority) or *delegated* (customer authority). Their opaque credentials have a purpose (`independent`, `bootstrap`, `delegated`, `task`) and are stored only as SHA-256 hashes, shown once, and revocable.
- **Endpoint registry.** Only registered method and path templates are reachable. Raw paths are validated before any decoding, and the upstream URL is built from validated parameters only. Warden forwards only to the configured upstream origin, with no redirects and no proxy inheritance.
- **Customer consent.** The customer signs in through Warden against the upstream identity provider, which issues an Ed25519 JWT assertion. The customer approves an exact scope, and the agent exchanges a single-use code for a delegated credential.
- **Task grants.** Delegated agents create short-lived, narrower tasks (operations, resources, money, operation count). A task can never widen its delegation.
- **Deterministic policies.** A pure evaluator returns ALLOW, DENY or REVIEW. Deny overrides. REVIEW needs an explicit allow and never grants access by itself. Missing context or an error denies.
- **Trusted context.** Ownership and attributes come from the upstream's internal context endpoint, never from the agent.
- **Atomic budgets.** PostgreSQL row-locked reservations are made before dispatch. Settlement:
  - a confirmed success consumes the reservation;
  - a confirmed no-effect response releases it;
  - an ambiguous outcome keeps it as *unknown* and never releases or retries it.
- **Human approvals.** A REVIEW stores the exact validated request and returns 202. An administrator approves it, and Warden re-runs every check against current state and executes it at most once.
- **Audit and inspection.** Every decision and mutation is recorded with reason codes and policy versions. The dashboard has a request inspector that shows each authorization stage, recorded or not.
- **Dashboard.** A dark administration UI for the overview, requests, approvals, audit, agents, services, policies, delegations and tasks.

## Architecture
```mermaid
flowchart LR
  subgraph Clients
    A1[Independent agent<br/>Inventory Scout]
    A2[Delegated agent<br/>Shopping Assistant<br/>scripted or LLM]
    B[Administrator / customer<br/>browser]
  end
  subgraph Warden["Warden (FastAPI modular monolith)"]
    GW["/gateway/{service}/{path}<br/>data plane"]
    CP["/api/v1/*<br/>control plane"]
    EV[Pure policy evaluator]
  end
  WEB[Frontend<br/>nginx: static app,<br/>/api proxy, no gateway]
  PG[(PostgreSQL<br/>warden db, role warden_app)]
  MH[MerchantHub<br/>private upstream]
  MHDB[(merchanthub db,<br/>role merchanthub_app)]
  A1 -- bearer credential --> GW
  A2 -- bearer credential --> GW
  A2 -- delegation and tasks --> CP
  B -- HTTPS, session cookie + CSRF --> WEB --> CP
  GW --> EV
  GW -- service credential,<br/>validated path only --> MH
  CP -- identity assertion --> MH
  GW & CP --> PG
  MH --> MHDB
```
More diagrams, covering trust boundaries, the credential hierarchy, consent, the pipeline, approvals, reservations, unknown outcomes and database roles, are in [docs/architecture.md](docs/architecture.md).

## Authorization request lifecycle
1. Authenticate the bearer credential: purpose, expiry and revocation, plus the agent, delegation and task state.
2. Record the request, then validate the raw path and resolve a registered endpoint within the agent's organization.
3. Validate the request: strict JSON, schema, no query strings, and a required `Idempotency-Key` for budget-consuming operations.
4. Load the policies. For delegated agents, also load the delegation and task, and the current customer entitlements from the upstream.
5. Fetch trusted resource context and verify ownership.
6. Evaluate deterministically. A DENY is recorded and stops here; nothing is sent.
7. Check budget eligibility.
8. Branch on the decision:
   - **REVIEW:** store the approval and return 202;
   - **ALLOW:** atomically reserve the budget and persist the dispatch intent.
9. Dispatch with constructed headers and the service credential. No database transaction is open during the call.
10. Record the outcome:
    - confirmed success: the reservation is consumed;
    - confirmed no effect: the reservation is released;
    - timeout, reset or 5xx: the outcome is unknown and the reservation is retained.

## Examples
**Independent agent.** Inventory Scout may read the catalogue and inventory:
```
GET /gateway/merchanthub/inventory        -> 200
GET /gateway/merchanthub/reports/revenue  -> 403 access_denied (no_applicable_policy)
```
**Delegated agent.** Shopping Assistant acts for `customer_001` after consent, through a task:
```
POST /api/v1/agent/delegation-requests (bootstrap credential)  -> 201, consent URL for the customer
customer signs in and approves in the browser; the agent exchanges the one-time code -> delegated credential
GET  /gateway/merchanthub/orders/1042   -> 200 (their order)
GET  /gateway/merchanthub/orders/2045   -> 403 (another customer's order: indistinguishable from not existing)
POST /api/v1/agent/task-grants {order 1042, budget 10000, one refund} -> task credential
POST /gateway/merchanthub/orders/1042/refund {2500}  -> 201
POST /gateway/merchanthub/orders/1042/refund {7500}  -> 202 pending approval (fresh task) -> admin approves -> executed once
POST /gateway/merchanthub/orders/1042/refund {4000} on a task limited to 3000 -> 403 amount_limit_exceeded
```

## Quick start (local evaluation)
There is no hosted instance: Warden runs locally with Docker, and these steps start the complete application.

**Requirements:**
- Docker with Compose **2.24 or newer** (`docker compose version`);
- a POSIX shell (macOS or Linux; on Windows, use WSL);
- about 3 GB of free disk space;
- free loopback ports 28000 and 28443.

No paid service, no LLM and no cloud account are needed.
```sh
git clone <REPOSITORY_URL> warden && cd warden
demo/setup-env.sh     # creates .env with fresh random secrets and an Ed25519 key pair (Docker only; never overwrites)
demo/stack.sh up      # isolated "warden-demo" project: build, provision, migrate, seed, admin, TLS, start (first run: several minutes)
demo/stack.sh demo    # guided demonstration, scenarios 1 to 13 (prints PASS/FAIL per scenario)
```
1. Find your sign-in details with:
   ```sh
   grep -E '^(ADMIN_USERNAME|ADMIN_PASSWORD|MERCHANTHUB_DEMO_CUSTOMER_001_PASSWORD)=' .env
   ```
2. Open the dashboard at <https://127.0.0.1:28443>. Use exactly this address, since sign-in checks the browser origin. Your browser will warn about the self-signed loopback certificate; accept it for this address.
3. Sign in as the administrator. The customer account `customer_001` is used on the consent and `/customer` pages.

Agents and the gateway use <http://127.0.0.1:28000>.

| Command | Effect |
|---|---|
| `demo/stack.sh status` | containers and health |
| `demo/stack.sh logs` | follow logs |
| `demo/stack.sh down` | stop; data is kept; `demo/stack.sh up` starts it again |
| `demo/stack.sh reset` | **safe reset**: asks you to type `warden-demo`, deletes only that project's database, and provisions it again; run it before every fresh demonstration |
| `docker compose -p warden-demo -f docker-compose.yml -f docker-compose.demo.yml --profile llm down -v` | full removal, including the TLS certificate and model cache; run it yourself when you are done |

The **development** setup (Vite dev server on `127.0.0.1:5173`, backend on `127.0.0.1:8000`) and every manual provisioning step are in [docs/configuration.md](docs/configuration.md), along with the full environment variable reference, health checks and troubleshooting.

## Demo walkthrough
[docs/demo-guide.md](docs/demo-guide.md) walks through the 13 scenarios:
- the independent read and the revenue denial;
- consent, the owned and foreign orders;
- the direct refund, the review and approval, the revalidated execution;
- the limit denial, revocation and the refused credentials;
- the dashboard evidence.

`demo/stack.sh demo --approve-in-dashboard` pauses at scenario 8 so you can approve it in the UI yourself.

## Optional: LLM-powered Shopping Assistant
`demo/agents/llm_agent/` is a real tool-calling agent. It is standard-library Python and speaks any OpenAI-compatible endpoint; the default is a local Ollama model in the demo project, so no API key is needed.

It can only call six tools, and every one goes through Warden's gateway:
- `list_products`, `get_order`, `track_order`, `refund_order`;
- `delete_order` and `get_revenue_report`, which policy denies.

It never sees its own Warden credentials and has no MerchantHub access.

The optional download is about 10 GB (the Ollama image and a 1.9 GB model). It runs on CPU, so expect tens of seconds per answer.
```sh
docker compose -p warden-demo -f docker-compose.yml -f docker-compose.demo.yml --profile llm up -d ollama
docker compose -p warden-demo -f docker-compose.yml -f docker-compose.demo.yml --profile llm exec ollama ollama pull qwen2.5:3b
```
1. In the dashboard, go to Agents > Shopping Assistant > **Issue credential**, and copy the token. It is shown once.
2. Start the agent. The token is read without echo, so it stays out of your shell history:
   ```sh
   printf 'Agent credential: '; read -rs WARDEN_AGENT_TOKEN; echo; export WARDEN_AGENT_TOKEN
   demo/stack.sh agent
   unset WARDEN_AGENT_TOKEN
   ```
3. The agent prints a consent URL. Open it, sign in as `customer_001` and approve.
4. Chat, for example:
   - "What is the status of order 1042?"
   - "Refund $25 on order 1042, it arrived damaged."
   - "Refund $75 on order 1042."
   - "Show me order 2045."
   - "Delete order 1042."
5. `/approvals` checks pending approvals, and `/quit` exits.

For every tool call the terminal prints the model's chosen call (`[tool]`) and **Warden's authoritative result** (`[warden]`). That result comes from Warden's structured response, for example `EXECUTED (HTTP 201)`, `PENDING APPROVAL <id>: not executed yet`, `DENIED <reason>: not executed`, or `UNKNOWN OUTCOME: may have executed; not retried`, with the Warden request ID. The model's answer is labelled `model output, not authoritative`, because models can misstate outcomes. A hosted provider works with `LLM_BASE_URL`, `LLM_MODEL` and `LLM_API_KEY`. Recorded live runs are in [docs/kiro-usage.md](docs/kiro-usage.md).

## Testing
```sh
docker compose run --rm backend-tools python -m app.cli provision-databases --include-test-databases   # once
docker compose run --rm -e APP_ENV=test -e POSTGRES_DB=warden_test -e FRONTEND_URL=http://frontend:5173 backend-tools pytest
docker compose run --rm backend pytest tests/unit          # unit tests only
docker compose run --rm merchant-hub-test                  # MerchantHub
docker compose run --rm --no-deps frontend sh -c 'npm run typecheck && npm run build'
demo/stack.sh test-web                                     # production frontend raw-path tests (warden-demo)
```
- **What the suites use:** real PostgreSQL, a real MerchantHub on an isolated database for delegated and end-to-end tests, and Hypothesis property tests.
- **What the integration suite covers:** concurrency, failure injection, the scripted, guided and LLM-agent demonstrations (the LLM with a scripted model stand-in), and raw-socket frontend tests.
- **What protects the development data:** integration tests refuse to run unless the database is `warden_test`. A session guard blocks any request to the development MerchantHub.
- **Browser checks:** the real-Chrome check (`demo/browser/check.mjs`) runs only against isolated projects.

## Security model
The summary is below; [SECURITY.md](SECURITY.md) has the full threat model and the unresolved limitations.
- **Separation:** agent, administrator and customer authentication are separate. Agent credentials never reach admin APIs, and admin browser mutations need a session cookie, a CSRF token and an allowed Origin.
- **Least privilege:** effective authority is the intersection of policy, agent state, current customer entitlements, delegation and task. Agents cannot grant themselves authority.
- **Destinations:** only the configured upstream origin and registered endpoints are reachable. The frontend server never serves or proxies the gateway, and refuses ambiguous paths before proxying (see [architecture: proxy fix](docs/architecture.md#frontend-proxy-vulnerability-and-fix)).
- **Controlled execution, not exactly-once:** approvals and reservations ensure at most one dispatch per logical operation inside Warden, using stable upstream idempotency keys. A timeout after sending leaves the outcome *unknown*. Warden never retries it and does not reconcile it automatically.
- **Audit:** append-only through the application interface. It is **not tamper-proof**: the database role can modify rows.

## Known limitations
- No production-grade OAuth 2.0 or OpenID Connect integration; one configured identity provider.
- A single shared privileged upstream service credential.
- No automatic crash reconciliation for unknown or in-flight outcomes.
- Not verified with multiple Warden workers; the login rate limiter is in process.
- No production-scale performance testing; management lists are capped at 100 in the UI.
- No tamper-proof audit storage; no public deployment has been made or assessed.
- TLS for local evaluation only (self-signed, loopback). The gateway port is plain HTTP on loopback.
- The live LLM run was verified with a local `qwen2.5:3b` only; model explanations can be wrong, and Warden's recorded outcome is authoritative.

## How it was built (Kiro)
Warden was built with Kiro in nine sequential specifications. Each has requirements, a design and tasks with acceptance criteria (`.kiro/specs/01-*` to `09-*`), all under always-on steering documents (`.kiro/steering/`). Tasks were implemented one at a time and marked complete only after verification. Several security and correctness defects were found by that verification. [docs/kiro-usage.md](docs/kiro-usage.md) records the process, the decisions, the defects and the actual results.

## Repository layout
```
backend/          FastAPI app (app/*), Alembic migrations, unit and integration tests
frontend/         React + TypeScript + Vite + Tailwind dashboard; Dockerfile.web + deploy/ (nginx production serving)
demo/merchant_hub fictional upstream service (separate FastAPI app and database)
demo/agents/      scripted agents, guided demo, LLM agent (llm_agent/)
demo/browser/     real-browser verification (playwright-core with installed Chrome)
demo/stack.sh     the isolated warden-demo project
docs/             architecture, configuration, demo guide, reference, Kiro usage, submission materials
.kiro/            steering and the nine specifications
```

## License
Licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE). Third-party dependencies are installed by their package managers and keep their own licenses.
