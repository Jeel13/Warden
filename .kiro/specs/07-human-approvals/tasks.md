# Tasks — Human approvals and controlled execution

Implement one task at a time, run its tests and mark it done only after verification. Use Python for edits (BSD `sed`). Revised estimate: 5 to 6 hours.

- [x] 1. Specification 06 verification: regression tests for polling, delivery binding, cross-task idempotency, reservation revalidation and single settlement; fix the idempotency scope and settlement locking. (R0)
- [x] 2. Migration `0008_approvals`, model, constraint tests, evaluator helper. (R1, R2.1, R7.5)
- [x] 3. Pipeline refactor (`_authorize`, `_reserve`), approval creation with 202 and idempotency, update REVIEW tests. Regression. (R3, R4.1, R5, R13.3)
- [x] 4. Approval execution: principal by credential ID, revalidation, snapshot and requirement checks, claim transaction, outcome settlement of approvals. (R2.2–R2.5, R6.2, R7, R8, R9)
- [x] 5. Administrator and agent APIs and audit events. (R4.2, R4.3, R6, R10, R12)
- [x] 6. Integration tests (instrumented upstream and real MerchantHub): lifecycle, concurrency, revalidation, failures. (R13.2)
- [x] 7. Administrator approvals page. (R11)
- [x] 8. Scripted demo scenarios 1 to 16 and end-to-end test. (R13.1)
- [x] 9. Scope guards, full regression, development migration, README and `docs/kiro-usage.md`. (R13.3, R13.4)

## Coverage map
| Criterion | Tasks |
|---|---|
| R0 | 1 |
| R1, R2.1 | 2 |
| R2.2–R2.5 | 4 |
| R3 | 3 |
| R4.1 | 3, 4 |
| R4.2, R4.3 | 5 |
| R5 | 3 |
| R6.1, R6.3 | 5 |
| R6.2 | 4, 5 |
| R7, R8, R9 | 4, 6 |
| R10, R12 | 5 |
| R11 | 7 |
| R13.1 | 8 |
| R13.2 | 6 |
| R13.3, R13.4 | 3, 9 |
