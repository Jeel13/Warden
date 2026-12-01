---
inclusion: always
---
# Repository and architecture
Modular monolith with logical control and data planes, separate MerchantHub service and PostgreSQL. Management APIs live under /api/v1; protected requests under /gateway/{service_slug}/{path}. Resolve organization from authenticated principal before service lookup.

## Layout
- backend/app/core: settings, database, errors, shared types, authentication dependencies.
- backend/app/{organizations,services,identity,policies,delegation,tasks,approvals,gateway,audit}: domain modules; routes, schemas, models, services as needed.
- backend/migrations: Alembic; backend/tests: unit and integration suites.
- frontend/src/{api,components,features,pages,hooks,types}: typed API client and UI.
- demo/merchant_hub: separate FastAPI service; demo/agents: scripted HTTP clients; demo/scenarios: reproducible fixtures.
- docs: architecture decisions and actual Kiro usage evidence.

## Boundaries
Control plane manages registry, identities, grants, policies and approvals. Data plane authenticates, resolves registered endpoint, loads trusted context, evaluates policy, reserves authorization, forwards, records outcome. Policy evaluator is pure: no HTTP, DB or FastAPI dependencies. Context resolver obtains ownership and entitlements from trusted upstream interfaces. Upstream enforces business invariants and ownership at execution. Reuse the same enforcement pipeline for approved operations.

## Data model direction
Organizations, services, endpoints, agents, credentials, external_users, delegations, policies, task_grants, approvals, api_requests, audit_events; supporting consent sessions, one-time codes, admin authentication and durable reservations as needed. Add tables incrementally through feature migrations. Scope relationships by organization; enforce tenant consistency with composite constraints or equivalent validated transactional checks. Version policies; retain decision versions in audit. Do not implement all tables in foundation.

## Workflow
Read steering and current spec before changes. Implement one task at a time, run relevant tests, update task status only after verification. Do not silently expand scope or change security semantics. Record deviations and unresolved risks. Do not fabricate Kiro usage evidence.
