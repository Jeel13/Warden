# Tasks — Project foundation

Each task lists the acceptance criteria it implements or verifies.

- [x] 1. Repository setup: directories, `.gitignore` (including `.env`), `.env.example` with placeholders, README skeleton, `docs/kiro-usage.md` skeleton. (R4.5, R10.1, R10.2)
- [x] 2. Backend configuration: Settings with `APP_ENV`, required variables, placeholder denylist, production rules, no value leakage, and unit tests. Pin Python dependencies. (R4.1–4.4, R4.6, R8.1, R9.1)
- [x] 3. Request ID middleware, error envelope handlers, JSON logging with redaction rules, and unit tests. (R6.1–6.4, R8.1)
- [x] 4. Async database layer, `/health/live`, bounded `/health/ready`, and unit tests for liveness and the readiness failure path. (R2.1, R2.2, R2.3, R2.5, R8.1)
- [x] 5. Alembic async configuration, `organizations` migration, seed CLI, and integration test fixture for the isolated `warden_test` database with its safety guard. Integration tests for migration, seed idempotency and readiness against real PostgreSQL. (R3.1–3.3, R8.2, R8.3)
- [x] 6. Scope test: route table allowlist and 404 envelope for `/gateway/...` and `/api/v1/...`. (R8.4, R11.1)
- [x] 7. MerchantHub health-only service with its own pinned requirements, reusing the Python base image. (R2.4, R9.1, R11.2)
- [x] 8. Frontend shell with minimal disabled navigation, live and ready health badges, typed API client, Vite proxy, and committed lockfile. (R7.1–7.3, R9.2)
- [x] 9. Dockerfiles and Compose: required variables with `:?`, db healthcheck, internal MerchantHub healthcheck, loopback-only backend and frontend ports, no db or MerchantHub ports, development-only notice. (R1.1, R1.2, R2.4, R5.1, R5.2)
- [x] 10. End-to-end verification with recorded actual results: build, migrate, seed twice, health checks, stop the database and confirm 503, unit and integration tests, frontend build and type check, `docker compose ps` port review, startup failure with a missing variable and with a placeholder. (R1–R9, R11)
- [x] 11. Finalize README (setup, migration and seed commands, test commands, ports, limitations, development-only statement, deferred items) and `docs/kiro-usage.md` with actual usage and results. (R10.1–10.3)

## Coverage map
| Criterion | Tasks |
|---|---|
| R1.1, R1.2 | 9, 10 |
| R2.1–2.3, R2.5 | 4, 10 |
| R2.4 | 7, 9, 10 |
| R3.1–3.3 | 5, 10 |
| R4.1–4.4 | 2, 10 |
| R4.5 | 1 |
| R4.6 | 2 |
| R5.1, R5.2 | 9, 10 |
| R6.1–6.4 | 3, 10 |
| R7.1–7.3 | 8, 10 |
| R8.1 | 2, 3, 4 |
| R8.2, R8.3 | 5 |
| R8.4 | 6 |
| R8.5 | 10, 11 |
| R9.1 | 2, 7 |
| R9.2 | 8 |
| R10.1–10.3 | 1, 11 |
| R11.1 | 6 |
| R11.2 | 7 |

Implement one task at a time, run its tests, and mark a task done only after verification. Stop after the foundation acceptance criteria pass. Do not start other specs automatically.
