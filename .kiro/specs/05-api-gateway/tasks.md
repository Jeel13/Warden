# Tasks — API gateway and policy enforcement

Implement one task at a time, run its tests, and mark it done only after verification. Run the full regression suites after tasks 3, 6 and 9. Use Python or file-editing tools for edits (the host `sed` is BSD). Target effort: about 3 to 4 hours. Before this specification, the evaluator mutation check for ignored evaluation errors was run and recorded in `docs/kiro-usage.md`.

- [x] 1. Configuration, errors, evaluator order, logging. Add `MERCHANTHUB_SERVICE_CREDENTIAL` to `Settings` and the fixtures; new error codes with `extra`; evaluator delegation-before-entitlement with regression tests; security logger fields and path truncation; Compose variables and `backend-tools` dependency. (R7.6, R9.8, R11.3, R13.5, R14.1)
- [x] 2. Migration and persistence. `0006_api_requests`, `ApiRequest`, `RequestRecorder` with audit, constraint tests. (R10.1–R10.7, R11.1)
- [x] 3. Pure gateway modules and unit tests: `rawpath`, `bodyschema`, `contextparse`, `upstream_headers`, `reasons`, purity test. (R3.1–R3.3, R5.2–R5.6, R6.2, R9.3–R9.5)
- [x] 4. Upstream client with tests against a local socket server. (R9.1, R9.2, R9.6, R9.7, R9.9)
- [x] 5. Route resolution with service snapshot, pipeline, route, application wiring. Integration tests with the instrumented transport: authentication, separation, resolution, validation, enforcement, context, spoofing, corruption. (R1, R2, R4, R5, R6, R7, R8, R13.1)
- [x] 6. Failure and persistence tests: decision-persistence failure, outcome-persistence failure, unknown outcome, timeouts, connection failure, redirect, origin restriction, revocation, ASGI raw-path attacks, socket-level raw-path test. Update the scope guard. Regression. (R3.4, R10, R13.3, R13.4)
- [x] 7. Real MerchantHub integration tests for read operations and denial paths. (R13.2)
- [x] 8. Demonstration script and run it against the Compose stack. (R12)
- [x] 9. Full verification, README, `.env.example`, `docs/kiro-usage.md`. (R14, R11.4)

## Coverage map
| Criterion | Tasks |
|---|---|
| R1.1–R1.5 | 5, 6 |
| R2.1–R2.5 | 5 |
| R3.1–R3.3 | 3, 5 |
| R3.4 | 6 |
| R4.1, R4.2 | 5 |
| R5.1–R5.6 | 3, 5 |
| R6.1–R6.5 | 3, 5, 7 |
| R7.1–R7.5, R7.7 | 5 |
| R7.6 | 1 |
| R8.1–R8.6 | 5, 6 |
| R9.1, R9.2, R9.6, R9.7, R9.9 | 4, 6 |
| R9.3–R9.5 | 3, 5 |
| R9.8 | 1 |
| R10.1–R10.7 | 2, 5, 6 |
| R11.1 | 2, 5 |
| R11.2, R11.3 | 1, 5 |
| R11.4 | 9 |
| R12.1–R12.4 | 8 |
| R13.1 | 5 |
| R13.2 | 7 |
| R13.3 | 5, 6, 7 |
| R13.4 | 6 |
| R13.5 | 1, 6, 9 |
| R14.1 | 1, 9 |
