# Warden: project description

## Inspiration
AI agents are moving from answering questions to taking actions: refunding orders, changing accounts, moving money. The APIs they call were built for human-driven apps and for broad server-to-server keys. Handing an agent such a key gives it far more authority than any one task needs. It also leaves nobody able to say on whose behalf it acted, whether that person agreed, or what happened when a call timed out halfway.

## What it does
Warden is an authorization gateway between external AI agents and a provider's existing REST API.
- **Credentials:** agents get their own short-lived, revocable credentials and never see the provider's credentials.
- **Checks on every request:**
  - Warden authenticates the agent;
  - it allows only registered endpoints, after validating the raw path;
  - it checks ownership with trusted upstream context;
  - it applies the customer's explicit consent (delegation) and a narrow, short-lived task grant;
  - it reserves budgets atomically in PostgreSQL;
  - it evaluates deterministic policies in which deny always wins.
- **Recording:** every decision and outcome is recorded before or after the call.
- **Approvals:** risky actions wait for a human administrator. On approval, Warden re-checks everything and executes the exact stored request at most once.
- **Inspection:** a dashboard shows live activity, approvals, audit history and, per request, which authorization stages passed, failed or were never reached.

The demonstration upstream, MerchantHub, is a fictional shop with simulated refunds. It is driven by deterministic scripted agents and, optionally, by a real LLM agent using local Ollama.

## How we built it
- **Kiro specifications:** nine sequential specifications (requirements, design, tasks with acceptance criteria) under four always-on steering documents, which set the product scope and the mandatory security invariants.
- **Backend:** Python 3.12, FastAPI, SQLAlchemy 2 with async psycopg 3, Alembic and PostgreSQL 16.
- **Frontend:** React 19, TypeScript, Vite and Tailwind, served in production by nginx.
- **Infrastructure:** Docker Compose with separated database roles.
- **Testing:** real PostgreSQL in every integration test, Hypothesis property tests for the evaluator, concurrency and failure-injection tests, raw-socket path tests, real-Chrome browser verification, and fresh-installation runs.

## Challenges
- **Uncertain outcomes:** a refund that timed out may or may not have happened, and it must never be released or retried blindly. We made "unknown" a first-class state.
- **Approvals:** an approval must not become a blank cheque. Approval re-runs the whole pipeline against current state, binds the exact request with a hash, and claims it under row locks.
- **Our own mistakes:**
  - an idempotency scope that let a refund execute twice under a new task;
  - a test fixture that reached the development upstream;
  - a development proxy that normalized `/api/../gateway/...` into the gateway;
  - an upgrade-compatibility gap in the idempotency fix itself.

  Each was found by verifying the previous step before building the next, and each now has a regression test.

## Accomplishments
- **End-to-end scenario:** independent and delegated agents, consent, ownership, tasks, budgets, review and approval, revocation and audit, with each step verified against real responses.
- **Test results:**
  - 1397 backend tests passing, plus 47 production frontend checks;
  - 109 MerchantHub tests;
  - 32/32 real-browser checks against both the development and the production-served frontend;
  - the guided 13-scenario demonstration passing on a fresh installation.
- **Live LLM run:** a real local model (`qwen2.5:3b`) acted through Warden. It was allowed, sent to review and denied exactly as policy dictated, and it never saw its own credentials.

## What we learned
- Authorization for agents is mostly about *authority composition* (policy ∩ consent ∩ task ∩ ownership ∩ budget) and *honest uncertainty*, more than about authentication.
- Deterministic decisions and explicit, recorded evidence make the system explainable to the people approving actions.
- Verifying every layer, including the dev server in front of it, catches what reviews miss.

## What's next
- Standards-based OAuth 2.0 and OpenID Connect delegation, multiple identity providers and per-customer upstream tokens instead of one shared service credential.
- Reconciliation of unknown outcomes with upstream idempotency lookups.
- Multi-worker verification, a tamper-evident audit log and OpenAPI-driven endpoint registration.
- A policy simulator.
