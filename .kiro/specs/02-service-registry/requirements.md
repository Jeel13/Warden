# Requirements — Service registry and MerchantHub

## Goal
Provide a generic, organization-scoped service and endpoint registry, a framework-independent endpoint resolver, and a protected, persistent MerchantHub demo upstream. Warden gains no agent authentication, policy evaluation, delegation, task grants, approvals, administrator authentication or gateway in this specification.

## Terms
- **Route signature**: method plus path template with every parameter name replaced by `{}`.
- **Context path**: a path template, stored in the registry, that a future gateway uses to fetch trusted resource context from the upstream.
- **Runtime role**: a PostgreSQL login role used by a running service. **Admin role**: the PostgreSQL superuser created by the container.

## R1. Registry data model
1.1 A new Alembic revision shall add `services` and `endpoints`. The foundation revision shall remain unchanged. The migration shall upgrade from the foundation head and downgrade cleanly.
1.2 `services` shall have: UUID `id`; `organization_id` (foreign key to `organizations`); `name`; `slug`; `upstream_base_url`; `auth_config` (JSONB); `enabled`; `timeout_ms`; `created_at` and `updated_at` as `timestamptz`.
1.3 The database shall enforce unique `(organization_id, slug)`, a unique `(organization_id, id)` pair for composite references, a slug format check, and `timeout_ms` between 100 and 10000.
1.4 `endpoints` shall have: UUID `id`; `organization_id`; `service_id`; `operation_id`; `method`; `path_template`; `route_signature`; `resource_context` (nullable JSONB); `request_schema` (nullable JSONB); `risk_level`; `enabled`; `created_at` and `updated_at` as `timestamptz`.
1.5 The database shall enforce a composite foreign key `(organization_id, service_id)` to `services(organization_id, id)`, unique `(service_id, operation_id)`, unique `(service_id, route_signature)`, and check constraints on `method` and `risk_level`.
1.6 Python code shall define explicit enums for method (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`) and risk level (`low`, `medium`, `high`).
1.7 Services and endpoints shall be disabled, not deleted. No delete operation shall exist for either.

## R2. Validation, destinations and secret references
2.1 Pydantic schemas with `extra="forbid"` shall validate all registry input. Slugs match `[a-z][a-z0-9-]{1,62}`. Operation IDs match `[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+`.
2.2 A path template shall consist of `/`-separated segments that are either literals (`[A-Za-z0-9_-]+`) or `{name}` parameters (`name` matches `[a-z][a-z0-9_]{0,31}`). Templates shall start with `/`, have no trailing slash, no empty segment, at most 8 segments, at most 200 characters, and no repeated parameter name. Regular expressions, wildcards and catch-all segments shall be rejected.
2.3 Registering a route whose route signature already exists in the service shall be rejected. Registering a route that could match the same concrete path and method as an existing route (for example `/orders/{id}` and `/orders/export`) shall also be rejected as ambiguous. The overlap check and the insert shall run under a lock on the service row, so concurrent registrations cannot both succeed.
2.4 `upstream_base_url` shall be an origin only: scheme `http` or `https`, a host, optional port, no user information, path other than `/`, query or fragment. It shall equal the origin in the `MERCHANTHUB_BASE_URL` setting after normalization. Any other destination shall be rejected at creation. Update of this field shall not be possible.
2.5 `auth_config` shall be `{"type": "bearer", "secret_ref": "env:<NAME>"}` and nothing else. `<NAME>` shall be in a fixed allowlist that contains only `MERCHANTHUB_SERVICE_CREDENTIAL`. The registry shall never store, return or log a secret value.
2.6 `resource_context`, when present, shall contain `resource_type` (`[a-z][a-z0-9_]{1,31}`), `id_param` (a parameter of the endpoint's path template) and `context_path` (a valid path template whose parameters are a subset of the endpoint's parameters and that includes `id_param`).
2.7 `request_schema`, when present, shall be a minimal, strictly validated object schema. Any unsupported construct (for example `pattern`, `$ref`, `oneOf`, `format`, nested objects, arrays) shall be rejected, not ignored. The accepted subset is: `type: object`, `additionalProperties: false`, `required`, and `properties` whose types are `integer` (optional `minimum`, `maximum`), `string` (optional `maxLength`, `enum`) or `boolean`. Its serialized size shall be at most 8 KiB. This specification stores and validates the schema only. Enforcement belongs to the gateway.
2.8 `method`, `path_template`, `operation_id`, `slug`, `upstream_base_url`, `auth_config` and `organization_id` shall be immutable after creation.
2.9 Changes to `resource_context` and `request_schema` are security-sensitive. Before any route can change them, the system shall audit the change and validate dependent policies. This is recorded as a requirement on Specification 03 and later specifications. It is not implemented here, and the only mutation paths in this specification are the seed and tests.

## R3. Registry service layer and management API contract
3.1 A registry service layer shall provide create, list, get and update for services, and create, list, get and update for endpoints. Every call shall take an organization ID and every query shall filter by it.
3.2 Reading or changing a record that belongs to another organization shall behave exactly like a missing record.
3.3 Updates shall be limited to: service `name`, `enabled`, `timeout_ms`; endpoint `enabled`, `risk_level`, `resource_context`, `request_schema`. Updates shall refresh `updated_at`.
3.4 List operations shall be paginated with a maximum page size of 100.
3.5 Domain failures shall use stable reason codes: `not_found`, `conflict_slug`, `conflict_operation_id`, `conflict_route`, `ambiguous_route`, `invalid_destination`, `invalid_auth_config`, `validation_error`.
3.6 The design shall specify the HTTP contract for `POST/GET /api/v1/services`, `GET/PATCH /api/v1/services/{id}`, and the equivalent endpoint routes under `/api/v1/services/{id}/endpoints`. This specification shall not mount any of these routes, and shall not add any administrator authentication bypass.
3.7 Registry mutation shall be reachable only from tests that call the service layer and from the explicit seed CLI.

## R4. Endpoint resolver
4.1 A pure resolver (no HTTP, database or FastAPI imports) shall accept a list of endpoint definitions, an HTTP method and a path, and shall return the endpoint ID, service ID, operation ID, extracted path parameters, resource context, request schema and risk level.
4.2 An organization-scoped asynchronous lookup shall accept an organization ID, a service slug, a method and a path. It shall load the service and its endpoints, and call the pure resolver.
4.3 The resolver shall reject, with distinct internal reason codes: unknown service (`service_not_found`), disabled service (`service_disabled`), unknown path (`operation_not_found`), known path with another method (`method_not_allowed`), disabled endpoint (`endpoint_disabled`), and invalid input (`invalid_path`, `invalid_method`).
4.4 The resolver shall treat the following as `invalid_path` without attempting a match: a path that does not start with `/`; contains `%`, `\`, `;`, `?`, `#`, a control character or a non-ASCII character; contains an empty segment or `//`; ends with `/`; has a segment of `.` or `..`; exceeds 512 characters; or has more than 8 segments.
4.5 A parameter value shall match `[A-Za-z0-9_-]{1,64}`. Matching shall be case-sensitive and shall consider all endpoints, including disabled ones, so a disabled endpoint never falls through to another route.
4.6 If more than one endpoint matches a method and path, the resolver shall fail closed with `ambiguous_route`. Matching shall not depend on endpoint order.
4.7 A pure function shall render a template from validated parameters and shall reject missing, extra or unsafe values. It shall be the only way this code builds a path from a template.
4.8 The resolver input is the raw, undecoded request path. Validation shall happen before any decoding or normalization. The future gateway shall supply the ASGI `raw_path` (not the decoded `path`) and shall not normalize the path first. This is a requirement on the gateway specification.

## R5. Database roles and provisioning
5.1 Warden shall connect with a non-superuser runtime role (`POSTGRES_USER`) that owns the `warden` database. MerchantHub shall connect with a different non-superuser runtime role that owns the `merchanthub` database. The admin role shall be used only by the provisioning command and the tests that need it.
5.2 An explicit, idempotent command shall create or update both roles and the MerchantHub database, set role passwords from environment values, revoke `CONNECT` from `PUBLIC` on both application databases and on the `postgres` database, grant `CONNECT` only to the owning role, and transfer ownership of existing Warden tables to the Warden role.
5.3 The same command shall work on a fresh PostgreSQL volume and on an existing foundation development volume, and shall not delete or recreate existing data. It shall not rely on `/docker-entrypoint-initdb.d`.
5.4 With `--include-test-databases`, the command shall also create empty `warden_test` and `merchanthub_test` databases with the same ownership and `CONNECT` rules.
5.5 The Warden runtime role shall be unable to connect to the MerchantHub database, and the MerchantHub role shall be unable to connect to the Warden database. Neither shall be a superuser or hold `CREATEDB` or `CREATEROLE`.
5.6 The admin credentials shall not be present in the `backend`, `merchant-hub` or `frontend` services. The provisioning command and the tests that need admin access shall run in a tools-only Compose service (profile `tools`) that is not started by `docker compose up`.
5.7 Changing `POSTGRES_*` variables does not change credentials inside an initialized volume. The existing volume's superuser (the foundation `POSTGRES_USER`) shall become the admin role with its existing password. The runtime roles shall be created by the provisioning command, not by container initialization.
5.8 Upgrading the local `.env` shall add or change only the keys required by this specification, shall preserve unrelated values, shall generate new secrets without printing them, and shall leave a backup that is excluded from version control.

## R6. MerchantHub service security
6.1 MerchantHub shall expose `/health` without authentication. Every other request, including unknown paths, shall require `Authorization: Bearer <MERCHANTHUB_SERVICE_CREDENTIAL>` compared in constant time. A missing or wrong credential shall return 401 with the same body.
6.2 `MERCHANTHUB_SERVICE_CREDENTIAL` shall be required, at least 32 characters, and not a placeholder. MerchantHub shall fail to start otherwise.
6.3 MerchantHub shall read `X-Warden-Customer-Id` only after the credential check succeeds. A request with this header is delegated for that customer. A request without it is independent.
6.4 For delegated requests, MerchantHub shall return 404 `not_found` for orders and customers that belong to another customer, and 403 `forbidden_for_delegated` for `GET /inventory` and `GET /reports/revenue`.
6.5 MerchantHub shall use PostgreSQL through its own runtime role and shall not read from or write to Warden tables. MerchantHub shall create its schema with an explicit, idempotent `init-schema` command. It is exempt from the Warden Alembic requirement because it is a demonstration service, and this exception shall be documented. Warden shall continue to use Alembic.
6.6 MerchantHub shall not log request bodies, credentials or identity headers. Its error responses shall not contain internal exception details.
6.7 MerchantHub shall not publish a host port.
6.8 The documentation shall state that `MERCHANTHUB_SERVICE_CREDENTIAL` is a privileged service credential, that holding it allows asserting any customer identity, that only authenticated Warden requests may supply trusted identity headers, and that this is an accepted MVP limitation.

## R7. MerchantHub data and operations
7.1 PostgreSQL shall persist customers, orders and refunds, with foreign keys and check constraints for positive totals and refund amounts and `0 <= refunded_cents <= total_cents`. Customers contain only `id` and `name`. Products and inventory shall be static fictional datasets in code.
7.2 Monetary values shall be integer cents with currency `USD`.
7.3 `seed` shall insert deterministic fictional data idempotently: `customer_001` with orders 1042 and 1043, and `customer_002` with orders 2045 and 2046. Re-running it shall not change existing rows or remove refunds.
7.4 MerchantHub shall implement: `GET /products`, `GET /inventory`, `GET /orders/{order_id}`, `GET /orders/{order_id}/tracking`, `POST /orders/{order_id}/refund`, `DELETE /orders/{order_id}`, `GET /customers/{customer_id}`, `GET /reports/revenue`. Tracking shall be derived from the order status. Revenue shall be a simple sum over non-deleted orders.
7.5 `order_id` shall be a positive integer of at most 9 digits written without sign, spaces or separators. `customer_id` shall match `[a-z0-9_]{1,64}`. Other values shall return 422.
7.6 `DELETE /orders/{order_id}` shall soft-delete. Afterwards the order shall behave as nonexistent for every endpoint, shall not appear in revenue, and shall have no context.

## R8. Refunds
8.1 A refund request shall contain exactly `amount_cents` (JSON integer, at least 1 and at most 100000000, not a boolean or float) and `currency` (`USD`), and optionally `reason` (string, at most 200 characters). Unknown fields shall be rejected.
8.2 A refund request shall carry an `Idempotency-Key` header matching `[A-Za-z0-9_-]{16,64}`. A missing or malformed key shall be rejected.
8.3 MerchantHub shall reject a mutation request body that contains duplicate JSON keys, is not valid UTF-8 JSON, or is larger than 4 KiB.
8.4 A refund shall succeed only if the order exists, is not deleted or cancelled, and `amount_cents` does not exceed the refundable balance (`total_cents - refunded_cents`). Otherwise it shall return 409 `refund_exceeds_balance` or 409 `order_not_refundable`.
8.5 Refund creation shall lock the order row and update `refunded_cents` and insert the refund in one transaction. Concurrent refunds on one order shall never exceed the balance.
8.6 Replaying a key with identical parameters (order, amount, currency) shall return the original refund with status 200 and shall not change the balance. Replaying a key with different parameters shall return 409 `idempotency_key_conflict`. Concurrent requests with the same key shall create one refund.
8.7 Ownership shall be checked before an idempotent replay is returned.
8.8 Refund responses shall state `simulated: true`. No real payment system shall be called.

## R9. Trusted authorization context
9.1 MerchantHub shall expose `GET /internal/context/orders/{order_id}` and `GET /internal/context/customers/{customer_id}`, protected like every other non-health route.
9.2 An order context shall contain `resource_type` (`order`), `resource_id`, `owner_id`, `status` and `refundable_amount_cents`. A customer context shall contain `resource_type` (`customer`), `resource_id`, `owner_id` (the customer itself), `status` and `refundable_amount_cents` of `null`.
9.3 `refundable_amount_cents` shall be 0 for cancelled orders and shall equal `total_cents - refunded_cents` otherwise. Missing and deleted orders shall return 404.
9.4 Context endpoints shall not apply the delegated customer filter, because Warden is their only caller. They shall not be registered as agent-callable operations.
9.5 Warden's registry shall describe the context lookup only through generic `resource_context` configuration (R2.6). Warden code shall contain no MerchantHub business logic.

## R10. Seed
10.1 The existing `seed` CLI command shall also register the MerchantHub service (slug `merchanthub`) and its eight endpoints, using the registry service layer, in the `merchanthub-demo` organization.
10.2 The seed shall create missing records, leave existing records unchanged, report a definition that differs from the seed as drift, and be safe to run repeatedly.
10.3 Operation IDs shall be `products.read`, `inventory.read`, `orders.read`, `orders.tracking`, `orders.refund`, `orders.delete`, `customers.read`, `reports.read`. The seed shall attach `resource_context` to the order and customer operations, and a `request_schema` to `orders.refund`.
10.4 MerchantHub shall provide `init-schema` and `seed` commands. No HTTP reset, seed or schema route shall exist.

## R11. Configuration and network
11.1 New Warden settings: `MERCHANTHUB_BASE_URL` (required, validated as an origin). Warden shall not receive `MERCHANTHUB_SERVICE_CREDENTIAL` in this specification.
11.2 New variables shall be listed in `.env.example` with non-secret placeholders: `POSTGRES_ADMIN_USER`, `POSTGRES_ADMIN_PASSWORD`, `MERCHANTHUB_DB_NAME`, `MERCHANTHUB_DB_USER`, `MERCHANTHUB_DB_PASSWORD`, `MERCHANTHUB_BASE_URL`, `MERCHANTHUB_SERVICE_CREDENTIAL`. Placeholders shall be rejected at startup.
11.3 PostgreSQL and MerchantHub shall not publish host ports. Backend and frontend ports remain loopback only.
11.4 No new infrastructure, paid service or additional database container shall be introduced.

## R12. Tests
12.0 Tests shall focus on security and business invariants, not on test count.
12.1 Warden tests shall cover: registration; organization isolation; duplicate slug, operation ID and route; ambiguous templates; immutable fields; disabled services and endpoints; destination and secret-reference rejection; resolver matching, parameter extraction and every rejection in R4; template rendering; idempotent seed and drift reporting; database role isolation.
12.2 MerchantHub tests shall cover: credential enforcement on every route including unknown paths; `/health` without credential; context correctness; ownership enforcement for delegated requests; unauthenticated identity headers being ignored; refund validation, idempotency, conflict, balance and concurrency; soft delete; seed idempotency.
12.3 Integration tests shall use the Compose PostgreSQL service and the isolated `warden_test` and `merchanthub_test` databases, and shall keep their safety guards.
12.4 The foundation scope guards shall be updated to an explicit approved-route allowlist per service, and shall still reject gateway, administrator login, agent, token, consent, policy, approval, reset and management routes.
12.5 Existing foundation regression tests shall pass. Changes to them shall be limited to the table set, the route allowlist, environment fixtures and compose commands, and shall be recorded.
12.6 Verification shall record actual results. Checks that were not run shall not be reported as passing.

## R13. Documentation and scope limits
13.1 The README shall describe the new variables, the order `up` → `provision-databases` → `alembic upgrade head` → seeds, the upgrade steps for an existing development volume, and the revised test commands.
13.2 `docs/kiro-usage.md` shall record decisions, deviations and actual results.
13.3 Not in scope: administrator authentication, mounted management routes, agent tokens, policy evaluation, delegation, task grants, approvals, the gateway proxy, runtime context retrieval, audit events, OpenAPI import, registry frontend pages, and a MerchantHub reset command.
13.4 The README and `docs/kiro-usage.md` shall record the MerchantHub schema-management exception, the privileged-credential limitation (6.8) and the security-sensitive change requirements (2.9).
