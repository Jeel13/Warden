# Tasks — Customer delegation and task-scoped authorization

Implement one task at a time, run its tests and mark it done only after verification. Run all regression suites after tasks 4, 8 and 11. Edits use Python (BSD `sed` on the host). Revised estimate: 7 to 9 hours.

- [x] 1. Dependencies, keys and configuration: PyJWT and cryptography pins (both services), Ed25519 key pair and demo customer passwords in `.env`, settings and validation in both services, `.env.example`, Compose variables, `merchanthub_e2e` provisioning, MerchantHub mount for `backend-tools`. (R1.2, R2.1, R12)
- [x] 2. MerchantHub: schema additions, scrypt passwords, seed, assertion and entitlement routes, delegated business checks, tests. (R1.1–R1.3, R6.1, R6.4)
- [x] 3. Migration `0007_delegation`, models, credential purpose data step, constraint tests. (R3.1, R3.2, R5.1, R7.1, R7.3, R8.5, R11.1)
- [x] 4. Pure scope module, assertion verification, authenticator purposes and parent checks, admin issuance purposes, unit and integration tests. Regression. (R2.2–R2.4, R3.3–R3.6, R4.2, R7.2)
- [x] 5. Customer authentication, consent, code exchange, agent delegation-request APIs, customer and admin delegation APIs, tests. (R1.4, R1.5, R4, R5.3, R10, R11.2)
- [x] 6. Task grants and endpoint controls (seed), APIs, tests. (R7)
- [x] 7. Gateway integration: delegated authority, entitlements, ownership, task requirement, budgets, reservation transaction, settlement, idempotency, customer header, tests with the instrumented upstream. (R6.2, R6.3, R8, R9)
- [x] 8. Real MerchantHub harness and end-to-end tests with real refunds on `merchanthub_e2e`, concurrency tests. Regression. (R14.1, R14.2)
- [x] 9. Frontend consent and customer pages, build and HTTP check. (R13)
- [x] 10. Scripted demonstration client run against the isolated stack. (R14.2)
- [x] 11. Scope guards, full regression, development database migration and seed, README, `.env.example`, `docs/kiro-usage.md`. (R14.3, R14.4, R2.5)

## Coverage map
| Criterion | Tasks |
|---|---|
| R1.1–R1.3 | 2 |
| R1.4, R1.5 | 5 |
| R2.1 | 1 |
| R2.2–R2.4 | 4 |
| R2.5 | 11 |
| R3.1, R3.2 | 3 |
| R3.3–R3.6 | 4 |
| R4.1–R4.10 | 4, 5 |
| R5.1 | 3 |
| R5.2 | 7 |
| R5.3 | 5 |
| R6.1, R6.4 | 2 |
| R6.2, R6.3 | 7 |
| R7.1–R7.6 | 3, 4, 6 |
| R8.1–R8.8 | 3, 7, 8 |
| R9.1–R9.5 | 7 |
| R10.1–R10.4 | 5, 6 |
| R11.1 | 3 |
| R11.2, R11.3 | 5, 6, 7 |
| R12.1, R12.2 | 1 |
| R13.1 | 9 |
| R14.1, R14.2 | 8, 10 |
| R14.3, R14.4 | 11 |
