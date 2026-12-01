# Tasks — Deterministic policy engine

Implement one task at a time, run its tests, and mark it done only after verification. Run the full regression suites after tasks 5, 8 and 10. Use Python or file-editing tools for edits (the host `sed` is BSD). Target effort: about 3 hours.

- [x] 1. Pure domain, field catalogue, context and strict JSON. `domain.py`, `fields.py`, `context.py`, `strictjson.py`, with unit tests for context validation, field lookup and duplicate-key rejection. (R1.1, R3.7, R4.1, R4.2, R5.1–R5.5)
- [x] 2. Policy definition parser and endpoint-metadata checker. Limits, operators, strict types, trusted-only `value_from`, safe error paths. Unit tests for every rejection. (R3.1–R3.6, R4.3, R4.4)
- [x] 3. Pure evaluator. All decision semantics, evidence ordering, strict comparisons, missing-field handling. Unit tests for each semantic and the purity test. (R1.1, R1.2, R6.1–R6.9, R10.1)
- [x] 4. Property tests. Add pinned Hypothesis. Four properties from R10.2. (R9.3, R10.2)
- [x] 5. Migration, model, audit `details`, error codes. Revision `0005_policies`, `PolicyRow`, `AuditService` details validation, `invalid_policy`, `invalid_reference`, `version_conflict`, `detail` in the envelope. Tests for constraints, migration up and down, details validation. Regression. (R2.1–R2.4, R7.8 audit shape)
- [x] 6. Policy service and loader. Organization-scoped create, update, enable, disable, load; reference validation; versioning; locking; canonical definitions. Integration tests: references, cross-organization, versions, stale versions, race, unchanged update, audit details, rollback, loader and loader-to-evaluator scenarios. (R2.3, R2.5, R7.3–R7.8, R10.3)
- [x] 7. Routes. Strict body parsing, Pydantic request models, six routes, mounted. Integration tests: authentication, CSRF, isolation, duplicate JSON keys, error codes, no delete route. (R1.3, R1.4, R7.1, R7.2, R7.6, R7.7, R7.9, R3.7)
- [x] 8. Demonstration seed. Agents and five policies, drift reporting, exit codes, extended `seed`. Tests: first and repeated runs, drift, no credentials, delegations or tasks, evaluation of the demo scenarios from the seeded rows. (R8.1–R8.5, R10.3)
- [x] 9. Scope guard. Add the six approved routes and keep rejecting later-specification routes. Update table-set assertions. (R9.2, R10.4)
- [x] 10. End-to-end verification and documentation. Apply the migration to the development database, run the seed twice, run all suites, then README and `docs/kiro-usage.md`. (R9.1, R11)

## Coverage map
| Criterion | Tasks |
|---|---|
| R1.1, R1.2 | 1, 3 |
| R1.3, R1.4 | 7 |
| R2.1, R2.2, R2.4 | 5 |
| R2.3 | 6, 7 |
| R2.5 | 6 |
| R3.1–R3.6 | 2 |
| R3.7 | 1, 7 |
| R4.1, R4.2 | 1 |
| R4.3, R4.4 | 2 |
| R5.1–R5.5 | 1 |
| R6.1–R6.9 | 3 |
| R7.1, R7.2, R7.6, R7.7, R7.9 | 7 |
| R7.3–R7.5, R7.8 | 6 |
| R8.1–R8.5 | 8 |
| R9.1 | 10 |
| R9.2 | 9 |
| R9.3 | 4 |
| R10.1 | 1–3 |
| R10.2 | 4 |
| R10.3 | 6–8 |
| R10.4 | 5, 9, 10 |
| R10.5 | 6, 8 |
| R11.1, R11.2 | 10 |
