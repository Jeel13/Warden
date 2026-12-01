# Tasks — Identity and credential management

Implement one task at a time, run its tests, and mark it done only after verification. Run the foundation, registry and MerchantHub regression suites after tasks 3, 7 and 9. Target effort: about 2.5 to 3 hours. If time is short, simplify the frontend (task 8) before reducing any backend requirement.

- [x] 1. Configuration, errors and dependency. Add the new settings (`ADMIN_ALLOWED_ORIGINS`, credential TTLs) with validation, the `ApiError` type and new reason codes with status mapping, `argon2-cffi` pin, `.env.example`, Compose variables and the `admin-provision` service, and the local `.env` extension. Unit tests for configuration and error mapping. (R3.3, R6.3, R10.3–R10.5)
- [x] 2. Migrations and models. Revisions `0003_audit_events` and `0004_identity`; models and enums; the `AuditService` with metadata validation. Tests: upgrade, downgrade and re-upgrade; database constraint rejections (duplicate username, name, hash; cross-organization references; invalid enums; null organization on a non-login event); audit metadata filter. Update the table-set assertion. (R5.1, R6.1, R6.7, R9.1, R9.2, R10.1, R10.2)
- [x] 3. Administrator authentication core. Password hashing, tokens, session create, lookup, revoke, CSRF derivation, cookie helpers, bounded limiter, provisioning function and CLI command. Tests: hashing and dummy verification, token format, limiter bounds, cookie attributes, provisioning idempotency and mismatch exit code, `--update-password` session revocation. (R1.1–R1.6, R2.1, R2.6, R4.2)
- [x] 4. Authentication routes and dependencies. `login`, `logout`, `me`, `current_admin` and `admin_mutation`, origin and CSRF enforcement, rate limiting, audit events. Tests: login and generic failure, stored-hash checks, expiry, logout revocation, disabled administrator, CSRF and origin matrix, rate limit, secret absence in responses, audit rows and logs. (R2.1–R2.8, R3.1–R3.4, R4.1, R4.3, R9.3 auth events, R9.5, R12.1)
- [x] 5. Agents and credentials. `AgentService`, schemas, `router_agents`, audit events. Tests: unauthorized access, registration and validation, lifecycle and terminal revocation with credential cascade, organization isolation, credential issuance and listing, TTL bounds, multiple credentials, revocation, atomic audit rollback. (R5.1–R5.6, R6.1–R6.7, R9.3, R9.4)
- [x] 6. Agent authenticator. `AgentPrincipal`, `authenticate_agent`, `agent_principal` dependency. Tests with a test-only application: valid, malformed, unknown, expired, revoked, suspended, reactivated, revoked agent; immediate rejection after revocation; delegated principal type; separation from administrator sessions in both directions. (R7.1–R7.6, R2.7)
- [x] 7. Registry management routes. Mount the eight routes with administrator authentication, administrator-derived organization, sensitive-update restriction, error mapping and audit events; add seed audit events. Tests: authorization on every route, organization derivation, destination, overlap, immutable and sensitive updates, allowed updates, audit. (R8.1–R8.6, R9.3 registry events)
- [x] 8. Frontend. Typed auth client, session hook, login page, shell with administrator and organization and logout. Type check and build. Exercise login, `me`, logout through the Vite proxy with `curl`. (R11.1–R11.3)
- [x] 9. Scope guard and regression. Update the route allowlist to the approved routes, then run the foundation, registry and MerchantHub suites. (R12.2, R12.3)
- [x] 10. End-to-end verification and documentation. Apply migrations to the development database, provision the administrator, check port and environment exposure of `ADMIN_PASSWORD`, run the full suites, update README and `docs/kiro-usage.md` with decisions, deviations and actual results. (R1.5, R10.2, R12.4)

## Coverage map
| Criterion | Tasks |
|---|---|
| R1.1–R1.4, R1.6 | 3 |
| R1.5 | 1, 10 |
| R2.1–R2.8 | 3, 4, 6 |
| R3.1–R3.4 | 1, 4 |
| R4.1–R4.3 | 3, 4 |
| R5.1–R5.6 | 2, 5 |
| R6.1–R6.7 | 1, 2, 5 |
| R7.1–R7.6 | 6 |
| R8.1–R8.6 | 7 |
| R9.1, R9.2 | 2 |
| R9.3 | 4, 5, 7 |
| R9.4 | 5 |
| R9.5 | 4 |
| R9.6, R9.7 | 2, 10 |
| R10.1, R10.2 | 2, 10 |
| R10.3–R10.5 | 1 |
| R11.1–R11.3 | 8 |
| R12.1 | 3–7 |
| R12.2, R12.3 | 9 |
| R12.4 | 10 |
