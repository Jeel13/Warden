# Tasks — Service registry and MerchantHub

Each task lists the acceptance criteria it implements or verifies. Implement one task at a time, run its tests, and mark it done only after verification. Run the foundation regression suite after tasks 2, 3 and 9. Target effort: about 3 to 4 hours.

- [x] 1. Configuration. Add `normalize_origin` (`app/core/urls.py`) and the `MERCHANTHUB_BASE_URL` setting with validation. Update `.env.example`, Compose variables (`${VAR:?}`) and the foundation test environment fixture. (R2.4, R11.1, R11.2, R12.5)
- [x] 2. Database roles and provisioning. Implement `provision-databases` (with `--include-test-databases`), the admin settings class, the `backend-tools` and `merchant-hub-test` Compose services (profile `tools`) and the `db` service changes. Upgrade the local `.env` with the safe script. Convert the Warden integration fixtures to reset the schema as the runtime role. Tests: role isolation, idempotent provisioning, data and ownership preservation. Verify on the existing volume that foundation data survives. Run the foundation regression suite. (R5.1–R5.8, R11.3, R12.3, R12.5)
- [x] 3. Registry migration and models. Revision `0002_service_registry`, `Service` and `Endpoint` models, enums. Tests: upgrade, downgrade, re-upgrade; database-level rejection of duplicates, cross-organization endpoints and out-of-range values. Update `test_organizations_schema`. (R1.1–R1.7, R12.1, R12.5)
- [x] 4. Path module and pure resolver (`paths.py`, `resolver.py`) with the unsafe-input table, overlap, determinism and rendering tests. No database. (R2.2, R2.3 pure part, R4.1, R4.3–R4.8, R12.1)
- [x] 5. Schemas and `RegistryService`: destination, auth reference, resource context, minimal request-schema subset, organization scoping, immutability, row-lock overlap check, error mapping. Tests for registration, isolation, duplicates, ambiguity, concurrency, immutability and rejections. (R2.1–R2.9, R3.1–R3.5, R3.7, R12.1)
- [x] 6. Database resolver facade `lookup.resolve_for_service` with organization-scoping and disabled-state tests. (R4.2, R4.3, R12.1)
- [x] 7. MerchantHub package: settings, database layer and `init-schema`, credential middleware, health, strict JSON parser, routes (read, context, delete, refund), refund transaction, seed command, Dockerfile and pins. Migrate the foundation MerchantHub tests. Tests: authentication, ownership, context, refund validation, idempotency, balance, concurrency, soft delete, seed and schema idempotency. (R6.1–R6.8, R7.1–R7.6, R8.1–R8.8, R9.1–R9.5, R10.4, R11.3, R12.2)
- [x] 8. Warden seed extension (`demo_seed.py`, drift report, exit codes) and tests. (R10.1–R10.3, R12.1)
- [x] 9. Scope guards: explicit approved-route allowlists for Warden and MerchantHub, with later-spec rejection tests. (R12.4, R3.6, R3.7, R13.3)
- [x] 10. End-to-end verification and documentation: provision, migrate, init and seed both databases on the existing volume and on a fresh volume, run all suites, review ports and process environments for admin credentials, confirm credential enforcement from inside the network. Update README and `docs/kiro-usage.md` with actual results, the Alembic exception and the privileged-credential limitation. (R5–R13)

## Coverage map
| Criterion | Tasks |
|---|---|
| R1.1–R1.7 | 3 |
| R2.1, R2.5–R2.9 | 5 |
| R2.2, R2.3 | 4, 5 |
| R2.4 | 1, 5 |
| R3.1–R3.5 | 5 |
| R3.6, R3.7 | 9 |
| R4.1, R4.3–R4.8 | 4 |
| R4.2 | 6 |
| R5.1–R5.8 | 2, 10 |
| R6.1–R6.8 | 7, 10 |
| R7.1–R7.6 | 7 |
| R8.1–R8.8 | 7 |
| R9.1–R9.5 | 7 |
| R10.1–R10.3 | 8 |
| R10.4 | 7 |
| R11.1, R11.2 | 1 |
| R11.3 | 2, 7, 10 |
| R11.4 | 10 |
| R12.0–R12.3 | 2–8 |
| R12.4 | 9 |
| R12.5 | 1, 2, 3, 7, 9, 10 |
| R12.6 | 10 |
| R13.1–R13.4 | 10 |
