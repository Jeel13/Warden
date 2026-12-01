# Tasks: Audit, dashboard and product experience
Implement one task at a time, run its tests and mark it done only after verification. Use Python for edits (host `sed` is BSD). Revised estimate: 7 to 9 hours.

- [x] 1. Migration `0009_dashboard_trace` (trace, origin with backfill, two audit indexes), the pure trace module with unit tests, and recorder and pipeline checkpoints. Trace integration tests for each pipeline exit. Regression. (R13.2, R13.3, R13.5, R4.1, R3.9)
- [x] 2. Dashboard summary and activity APIs, with aggregation tests (approval executions not double-counted, windows, empty buckets). (R3.1, R3.2, R4)
- [x] 3. Gateway request list and inspector APIs, audit event list and detail APIs (filters, pagination, redaction, cross-organization), budget breakdown endpoints and the endpoint `execution_control` field. (R3.3 to R3.8, R7.5, R9.2, R13.1, R13.4, R16.1)
- [x] 4. Frontend foundation: dark theme, router, API client with 401 handling, shared components, sidebar shell, health, sign-in and session-expiry flow, Vite `/gateway` middleware, and restyled customer pages. Type check and build. (R1, R2, R14.1)
- [x] 5. Overview page and the request explorer with the inspector. (R5, R13)
- [x] 6. Audit explorer. (R12)
- [x] 7. Agents page with credentials. (R6)
- [x] 8. Delegations and task grants pages. (R9, R10)
- [x] 9. Approvals page integration. (R11)
- [x] 10. Policies page with the JSON editor and conflict handling. (R8)
- [x] 11. Services page. (R7)
- [x] 12. Frontend origin integration test, isolated browser stack and browser verification run. (R14.2, R15)
- [x] 13. Scope guards, full regression, dev migration and smoke test, README (metric semantics, architecture) and `docs/kiro-usage.md`. (R16)

## Coverage map
| Criterion | Tasks |
|---|---|
| R0 | design §0 (verified before the specification) |
| R1, R2 | 4 |
| R3.1, R3.2, R4 | 2 |
| R3.3 to R3.8 | 3 |
| R3.9 | 1 |
| R5 | 5 |
| R6 | 7 |
| R7 | 3 (field), 11 |
| R8 | 10 |
| R9, R10 | 3 (budget), 8 |
| R11 | 9 |
| R12 | 6 |
| R13 | 1, 3, 5 |
| R14 | 4, 12 |
| R15 | 12 |
| R16 | 3, 13 |
