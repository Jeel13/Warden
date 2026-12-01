# Design — Service registry and MerchantHub

## 0. Review of the foundation and resulting constraints
The review of the completed foundation found the following. Each item shapes the design.

| Finding | Consequence |
|---|---|
| Warden's runtime connects as `POSTGRES_USER`, which is the container superuser. | A superuser can read any database, so "Warden has no access to MerchantHub tables" is false today. Runtime roles must be separated from the admin role (section 1). |
| Roles and databases cannot be created by `/docker-entrypoint-initdb.d` on an existing volume. | Provisioning is an explicit idempotent command that works on both volume types. |
| Foundation tables are owned by the superuser. | Provisioning transfers table ownership to the Warden role before the new migration runs. |
| Integration fixtures create and drop `warden_test` using the superuser. | Test databases are provisioned once with correct ownership. Fixtures reset the schema as the owning role. The admin credentials are used only by the provisioning command and the role-isolation test. |
| `test_organizations_schema` asserts the table set `{organizations, alembic_version}`. | It must include `services` and `endpoints`. |
| `demo/merchant_hub/tests/test_health.py` asserts MerchantHub has only `/health`. | It becomes an approved-route allowlist test. |
| The foundation scope test returns 404 for `/api/v1/...`. | No Warden route is mounted by this spec, so those assertions stay valid. The allowlist becomes data. |
| Administrator authentication does not exist. | Management routes are specified, not mounted. |
| The foundation settings validate every variable and reject placeholders. | New secrets use the same checks. Test fixtures that list the full environment gain `MERCHANTHUB_BASE_URL`. |
| MerchantHub is a flat module `main.py` with no database and its own requirements. | It becomes a package with its own config, database layer and pins. It uses an explicit `init-schema` command instead of Alembic (approved exception). It shares no code with the backend. |

## 1. Database roles and provisioning

### Roles
| Role | Purpose | Superuser | Used by |
|---|---|---|---|
| `POSTGRES_ADMIN_USER` | PostgreSQL superuser created by the container | yes | provisioning command, role-isolation test |
| `POSTGRES_USER` (default `warden_app`) | owns database `POSTGRES_DB` (`warden`) | no | backend, Alembic, seed, Warden tests |
| `MERCHANTHUB_DB_USER` (default `merchanthub_app`) | owns database `MERCHANTHUB_DB_NAME` (`merchanthub`) | no | MerchantHub, its Alembic, its tests |

The three role names must be different. Roles have `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`. The `db` container's `POSTGRES_USER` and `POSTGRES_PASSWORD` come from `POSTGRES_ADMIN_USER` and `POSTGRES_ADMIN_PASSWORD`. Backend and MerchantHub containers never receive the admin variables.

### Provisioning command
`python -m app.cli provision-databases [--include-test-databases]`, run only in the `backend-tools` Compose service (profile `tools`), which is the one place that holds admin credentials alongside the runtime passwords.

Steps, all idempotent, connecting as admin with autocommit and building SQL with `psycopg.sql` identifiers and literals:
1. For each runtime role: `CREATE ROLE` if absent, then `ALTER ROLE ... PASSWORD` and the attribute list (so rotating a password and re-running works).
2. `CREATE DATABASE merchanthub OWNER merchanthub_app` if absent. `ALTER DATABASE warden OWNER TO warden_app`.
3. `REVOKE CONNECT ON DATABASE warden, merchanthub, postgres FROM PUBLIC`. Grant `CONNECT` on `warden` to `warden_app` and on `merchanthub` to `merchanthub_app`.
4. Connect to `warden` as admin: set the owner of schema `public` and of every table in `public` (loop over `pg_tables`) to `warden_app`. `REASSIGN OWNED` is not used, because it would also move shared objects such as databases.
5. Connect to `merchanthub` as admin: set the schema owner to `merchanthub_app` and `REVOKE ALL ON SCHEMA public FROM PUBLIC`.
6. With `--include-test-databases`, repeat steps 2 to 5 for `warden_test` (owner `warden_app`) and `merchanthub_test` (owner `merchanthub_app`).

No data is dropped. Output reports each step's outcome, never a password.

### Order of operations (fresh and existing volumes)
```sh
docker compose up -d --build db
docker compose run --rm backend-tools python -m app.cli provision-databases
docker compose up -d --build
docker compose run --rm backend alembic upgrade head
docker compose run --rm merchant-hub python -m merchant_hub.cli init-schema
docker compose run --rm backend python -m app.cli seed
docker compose run --rm merchant-hub python -m merchant_hub.cli seed
```
Before the provisioning step the backend readiness probe returns 503 on a changed `.env`, which is the correct failure mode.

### Upgrading an existing foundation development volume
Changing `POSTGRES_*` variables does not change credentials inside an initialized volume, so the existing superuser (`warden`, with its existing password) becomes the admin role, and the runtime roles are created by the provisioning command. In `.env`:
1. `POSTGRES_ADMIN_USER=warden`, `POSTGRES_ADMIN_PASSWORD=<the old POSTGRES_PASSWORD>`.
2. `POSTGRES_USER=warden_app`, `POSTGRES_PASSWORD=<new generated value>`. `POSTGRES_DB=warden` is unchanged.
3. Add the new MerchantHub and credential variables.
The `db` container is recreated with the same volume. Data is preserved. The provisioning command then moves ownership of the existing tables.

The local `.env` is upgraded by a one-off script that reads the file, keeps every existing line, copies the old `POSTGRES_USER` and `POSTGRES_PASSWORD` into the admin keys, replaces the two runtime keys with `warden_app` and a newly generated password, appends the missing keys with generated secrets, writes the result with mode 600, and leaves a backup (`.env.pre-spec02`, ignored by `.gitignore`). It prints key names only, never values.

### Compose changes
- `db`: environment and healthcheck use the admin variables.
- `backend`: runtime variables plus `MERCHANTHUB_BASE_URL`.
- `merchant-hub`: `POSTGRES_HOST`, `POSTGRES_PORT`, `MERCHANTHUB_DB_*`, `MERCHANTHUB_SERVICE_CREDENTIAL`. `depends_on: db (healthy)`. No ports. Healthcheck unchanged (`/health` needs no database).
- `backend-tools` (profile `tools`): backend image; admin, runtime and MerchantHub role variables; used for provisioning and the Warden test suite.
- `merchant-hub-test` (profile `tools`): MerchantHub image built with `WITH_DEV=true`; `MERCHANTHUB_DB_NAME=merchanthub_test`; runtime role only.
- No new published ports.

## 2. Warden: registry

### Modules (`backend/app/services/`)
```
models.py       SQLAlchemy Service, Endpoint
enums.py        HttpMethod, RiskLevel
schemas.py      Pydantic input and output schemas, validators
paths.py        pure: parse_template, route_signature, templates_overlap, validate_request_path, match_template, render_template
resolver.py     pure: EndpointDefinition, ResolvedEndpoint, resolve(), ResolutionError(code)
lookup.py       async: resolve_for_service(session, organization_id, service_slug, method, path)
registry.py     RegistryService (organization-scoped create/list/get/update), RegistryError(code)
demo_seed.py    MerchantHub registration data and seed function
app/core/urls.py  normalize_origin() used by settings and the registry
```
`paths.py` and `resolver.py` import only the standard library, so they can be tested without a database and reused by the gateway.

### Tables (migration `0002_service_registry`)
```
services(
  id uuid pk default gen_random_uuid(),
  organization_id uuid not null references organizations(id),
  name text not null check (length(name) between 1 and 100),
  slug text not null check (slug ~ '^[a-z][a-z0-9-]{1,62}$'),
  upstream_base_url text not null,
  auth_config jsonb not null,
  enabled boolean not null default true,
  timeout_ms integer not null default 5000 check (timeout_ms between 100 and 10000),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (organization_id, slug),
  unique (organization_id, id))

endpoints(
  id uuid pk default gen_random_uuid(),
  organization_id uuid not null,
  service_id uuid not null,
  operation_id text not null check (operation_id ~ '^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$'),
  method text not null check (method in ('GET','POST','PUT','PATCH','DELETE')),
  path_template text not null,
  route_signature text not null,
  resource_context jsonb,
  request_schema jsonb,
  risk_level text not null check (risk_level in ('low','medium','high')),
  enabled boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  foreign key (organization_id, service_id) references services(organization_id, id),
  unique (service_id, operation_id),
  unique (service_id, route_signature))
```
`route_signature` is `"{METHOD} {template with {} for each parameter}"`. Methods and risk levels are text columns with CHECK constraints that mirror the Python enums, which avoids PostgreSQL enum migrations. The downgrade drops `endpoints` then `services`. Indexes: the unique constraints cover the lookups used.

### Validation and security rules
- **Templates and signatures** follow R2.2. `parse_template` returns segments (`Literal(text)` or `Param(name)`), and rejects everything else. There is no regex-based template syntax.
- **Overlap**: two routes with the same method and segment count overlap if every position is either two equal literals or involves at least one parameter. `/orders/{id}` and `/orders/export` therefore conflict. This is stricter than priority-based routing and makes matching order-independent.
- **Concurrency**: `create_endpoint` first runs `SELECT ... FROM services WHERE id = :id AND organization_id = :org FOR UPDATE`, then checks overlap against existing endpoints, then inserts. Two concurrent registrations on one service serialize.
- **Destination**: `normalize_origin(url)` lower-cases the scheme and host, drops a default port, and rejects userinfo, path (other than empty or `/`), query, fragment, whitespace, backslash and control characters. The registry compares the normalized value with `normalize_origin(settings.merchanthub_base_url)`. The same function validates the setting at startup. Gateway code later must re-check this at dispatch time and must never build a URL from request data.
- **Secret references**: `auth_config` is validated by a Pydantic model with `type: Literal["bearer"]` and `secret_ref` that must be exactly `env:MERCHANTHUB_SERVICE_CREDENTIAL`. The allowlist is a constant tuple, so a registry record cannot cause a future gateway to read `POSTGRES_PASSWORD` or any other variable.
- **Resource context**: the validator parses both templates with `parse_template`, checks that `id_param` and every context-path parameter exist in the endpoint template, and that the context path is relative. Context paths are data only and are rendered with `render_template`.
- **Request schema**: a restricted Pydantic model (section R2.7). No `pattern`, `$ref`, `oneOf` or other keywords are accepted, which avoids regular-expression denial of service and remote references. Enforcement is deferred to the gateway.
- **Error mapping**: unique-constraint violations are translated by constraint name (`uq_services_org_slug`, `uq_endpoints_service_operation`, `uq_endpoints_service_route`) into reason codes. The messages never echo input.

### Transactions
Registry methods receive an `AsyncSession`, call `flush()`, and never commit. The caller owns the transaction (`async with session.begin()`), which keeps the row lock held until the whole operation commits and keeps the layer reusable by CLI, tests and later routers.

### Management API contract (not mounted)
All routes sit under `/api/v1`, take the organization from the authenticated administrator principal (never from path or body), and return the standard error envelope.

| Route | Request | Success | Errors |
|---|---|---|---|
| `POST /services` | `name`, `slug`, `upstream_base_url`, `auth_config`, `timeout_ms?` | 201 service | 409 `conflict_slug`, 422 `invalid_destination` / `invalid_auth_config` / `validation_error` |
| `GET /services?limit&offset` | none | 200 list | none |
| `GET /services/{id}` | none | 200 service | 404 `not_found` |
| `PATCH /services/{id}` | any of `name`, `enabled`, `timeout_ms` | 200 service | 404, 422 |
| `POST /services/{id}/endpoints` | `operation_id`, `method`, `path_template`, `risk_level`, `resource_context?`, `request_schema?` | 201 endpoint | 404, 409 `conflict_operation_id` / `conflict_route`, 422 `ambiguous_route` / `validation_error` |
| `GET /services/{id}/endpoints` | none | 200 list | 404 |
| `GET /services/{id}/endpoints/{endpoint_id}` | none | 200 endpoint | 404 |
| `PATCH /services/{id}/endpoints/{endpoint_id}` | any of `enabled`, `risk_level`, `resource_context`, `request_schema` | 200 endpoint | 404, 422 |

Neither a service nor an endpoint has a delete route. Router code is **not written in this specification**. Writing it without an administrator principal would require either a bypass or a test-only override of an authentication dependency, and neither tests the real behavior. The specification for administrator authentication will add routers over the tested `RegistryService`. The contract above is the input to that work.

### Audit gap
Steering requires auditing administrative mutations. The audit table belongs to a later specification. Until then the only mutation paths are the seed CLI and tests, and `updated_at` is the only change record. This is recorded as an accepted gap, to be closed before any route is mounted.

## 3. Warden: endpoint resolver

### Pure core (`paths.py`, `resolver.py`)
```python
@dataclass(frozen=True)
class EndpointDefinition:
    endpoint_id: UUID; service_id: UUID; operation_id: str; method: str
    path_template: str; enabled: bool; risk_level: str
    resource_context: Mapping | None; request_schema: Mapping | None

@dataclass(frozen=True)
class ResolvedEndpoint:
    endpoint_id: UUID; service_id: UUID; operation_id: str; method: str
    path_template: str; path_params: Mapping[str, str]
    resource_context: Mapping | None; request_schema: Mapping | None; risk_level: str

def resolve(endpoints: Sequence[EndpointDefinition], method: str, path: str) -> ResolvedEndpoint
```
Algorithm:
1. Validate the method against the five allowed values (`invalid_method`).
2. `validate_request_path(path)` applies R4.4 and returns the segments (`invalid_path` on failure).
3. Compare each endpoint with the same segment count. A template matches if literals are equal and each parameter value matches `[A-Za-z0-9_-]{1,64}`.
4. Among the matches, pick those with the requested method. None and some matches for other methods gives `method_not_allowed`. No matches at all gives `operation_not_found`. More than one match gives `ambiguous_route`. A single match that is disabled gives `endpoint_disabled`.
5. Return the match with the extracted parameters.
The function never mutates input and does no I/O. The service-level disabled check is in `lookup.py`.

### Database facade (`lookup.py`)
`resolve_for_service(session, organization_id, service_slug, method, path)`:
1. `SELECT` the service with `organization_id = :org AND slug = :slug`. No row gives `service_not_found`.
2. `enabled = false` gives `service_disabled`.
3. Load all endpoints of the service (with the organization filter) and call `resolve`.
Reason codes are internal. The gateway specification decides which codes are visible to agents (it should hide the difference between unknown and disabled). Reads run in a short transaction and no row locks are taken.

### Raw path requirement for the gateway
Starlette decodes percent-escapes in `scope["path"]`. The gateway specification must pass `scope["raw_path"]` to the resolver, which rejects `%`. This is recorded as a hard requirement for that specification.

### Template rendering
`render_template(template, params)` requires exactly the template's parameter names, validates each value against the parameter pattern and returns the path. It is used for context paths here and for upstream paths in the gateway.

## 4. MerchantHub

### Package layout (`demo/merchant_hub/`)
```
merchant_hub/__init__.py
merchant_hub/config.py       settings (placeholder and length checks)
merchant_hub/database.py     async engine, DDL for init-schema, ORM models
merchant_hub/security.py     credential middleware, delegated identity extraction
merchant_hub/jsonbody.py     strict JSON parser (duplicate keys, size, UTF-8)
merchant_hub/routes.py       business routes, context routes and health
merchant_hub/refunds.py      refund transaction logic
merchant_hub/seed.py         deterministic data and static catalog
merchant_hub/cli.py          `init-schema`, `seed`
merchant_hub/main.py         create_app()
tests/   Dockerfile   requirements.in / requirements.txt / requirements-dev.txt
```
The container runs `uvicorn --factory merchant_hub.main:create_app`. Pins are generated like the backend's.

### Authentication
`CredentialMiddleware` (pure ASGI) lets exactly `GET /health` through. Every other request, including unknown paths, requires `Authorization: Bearer <token>`, compared with `hmac.compare_digest`. Failure returns 401 `{"error": {"code": "unauthorized", ...}}` with the same body for every failure. The identity header is parsed only after this check. A malformed or repeated `X-Warden-Customer-Id` returns 400 `invalid_identity`.

The shared credential is a privileged service credential. Anyone holding it can assert any customer identity. Only authenticated Warden requests may supply trusted identity headers, and the gateway must strip inbound `Authorization` and `X-Warden-*` headers before injecting its own. This is an accepted MVP limitation, documented in the README.

### Data model (`init-schema`)
`init-schema` runs `CREATE TABLE IF NOT EXISTS` statements in one transaction. It never alters or drops existing tables, so schema changes need a manual reset. This is the approved exception to Alembic.
```
customers(id text pk check (id ~ '^[a-z0-9_]{1,64}$'), name text not null)
orders(id integer pk check (id > 0),
       customer_id text not null references customers(id),
       status text not null check (status in ('processing','shipped','delivered','cancelled','deleted')),
       total_cents integer not null check (total_cents > 0),
       refunded_cents integer not null default 0,
       currency text not null default 'USD' check (currency = 'USD'),
       created_at timestamptz not null default now(),
       check (refunded_cents >= 0 and refunded_cents <= total_cents))
refunds(id uuid pk default gen_random_uuid(),
        order_id integer not null references orders(id),
        amount_cents integer not null check (amount_cents > 0),
        currency text not null check (currency = 'USD'),
        reason text, idempotency_key text not null unique, request_hash text not null,
        created_at timestamptz not null default now())
```
Products and inventory are static lists in `seed.py` (four fictional products with fixed prices and quantities). Tracking derives from the order status: `processing` has no tracking number, `shipped` and `delivered` report `TRK-<order_id>` with status `in_transit` or `delivered`, and `cancelled` reports `cancelled`.

### Seed data (deterministic)
| Order | Customer | Status | Total |
|---|---|---|---|
| 1042 | customer_001 | delivered | 12000 |
| 1043 | customer_001 | shipped | 4500 |
| 2045 | customer_002 | delivered | 8900 |
| 2046 | customer_002 | processing | 3000 |

Customer 001 is "Avery Example" and customer 002 is "Blake Example". `seed` uses `INSERT ... ON CONFLICT DO NOTHING` and never updates existing rows.

### Routes and rules
| Route | Independent caller | Delegated caller (`X-Warden-Customer-Id`) |
|---|---|---|
| `GET /products` | static list | static list (catalog data) |
| `GET /inventory` | static list | 403 `forbidden_for_delegated` |
| `GET /orders/{order_id}` | order | own order, otherwise 404 |
| `GET /orders/{order_id}/tracking` | derived tracking | own order, otherwise 404 |
| `POST /orders/{order_id}/refund` | refund | own order, otherwise 404 |
| `DELETE /orders/{order_id}` | soft delete, returns `{order_id, status: "deleted"}` | own order, otherwise 404 |
| `GET /customers/{customer_id}` | `{customer_id, name}` | own record, otherwise 404 |
| `GET /reports/revenue` | `{currency, gross_cents, refunded_cents, net_cents}` over non-deleted orders | 403 `forbidden_for_delegated` |
| `GET /internal/context/orders/{order_id}` | context | context (no customer filter) |
| `GET /internal/context/customers/{customer_id}` | context | context (no customer filter) |

Non-owned and missing resources both return 404. Deleted orders behave as missing everywhere. Path parameters are validated against `^[1-9][0-9]{0,8}$` (orders) and `^[a-z0-9_]{1,64}$` (customers) before conversion, so signs, spaces and underscores in numbers are rejected.

Context response example: `{"resource_type": "order", "resource_id": "1042", "owner_id": "customer_001", "status": "delivered", "refundable_amount_cents": 12000}`.

### Refund transaction
```
validate headers and strict body -> request_hash = sha256(order_id | amount_cents | currency)
BEGIN
  SELECT order FOR UPDATE            -- serializes concurrent refunds per order
  ownership check (delegated)        -- before any replay response
  SELECT refund by idempotency_key
    same hash  -> 200 original refund
    other hash -> 409 idempotency_key_conflict
  order status check, balance check  -> 409 order_not_refundable / refund_exceeds_balance
  INSERT refund; UPDATE orders SET refunded_cents = refunded_cents + :amount
COMMIT
```
A unique-key race between two different orders is handled by retrying the transaction once, so the second attempt sees the existing key. The `refunded_cents <= total_cents` check is a second line of defense. The strict body parser rejects: size over 4 KiB, non-UTF-8, invalid JSON, duplicate keys at any level, non-finite numbers, a non-object root, unknown fields, and non-integer, boolean or float amounts. A wrong `Content-Type` returns 415.

### Logging
Request log lines contain method, path, status and duration only. Bodies, headers and query strings are never logged.

## 5. Seeds

### Warden seed (`python -m app.cli seed`)
1. Seed the organization (existing behavior).
2. In the same transaction, call `RegistryService` for the organization `merchanthub-demo`: get service `merchanthub`; create it if absent with `upstream_base_url = settings.merchanthub_base_url`, `auth_config = {"type": "bearer", "secret_ref": "env:MERCHANTHUB_SERVICE_CREDENTIAL"}` and `timeout_ms = 5000`.
3. For each of the eight endpoints: create if its operation ID is absent. If present and its definition differs from the seed, count it as drift. The seed never modifies an existing record.
4. Print counts of created, unchanged and drifted records. Exit non-zero on drift so a developer sees it.

| Operation | Method and template | Risk | Resource context | Request schema |
|---|---|---|---|---|
| `products.read` | GET `/products` | low | none | none |
| `inventory.read` | GET `/inventory` | low | none | none |
| `orders.read` | GET `/orders/{order_id}` | low | order, `order_id`, `/internal/context/orders/{order_id}` | none |
| `orders.tracking` | GET `/orders/{order_id}/tracking` | low | same as above | none |
| `orders.refund` | POST `/orders/{order_id}/refund` | high | same as above | `amount_cents` integer 1 to 100000000, `currency` enum `USD`, `reason` string max 200. Required: the first two. |
| `orders.delete` | DELETE `/orders/{order_id}` | high | same as above | none |
| `customers.read` | GET `/customers/{customer_id}` | medium | customer, `customer_id`, `/internal/context/customers/{customer_id}` | none |
| `reports.read` | GET `/reports/revenue` | medium | none | none |

The seed definitions live in `demo_seed.py`. They are data passed through the generic registry, so no MerchantHub logic enters the registry or resolver.

### MerchantHub seed (`python -m merchant_hub.cli seed`)
Applies the data above to the `merchanthub` database. No reset command is added in this specification.

## 6. Configuration

New environment variables (`.env.example` gets placeholders):

| Variable | Used by | Notes |
|---|---|---|
| `POSTGRES_ADMIN_USER`, `POSTGRES_ADMIN_PASSWORD` | `db`, `backend-tools` | admin only |
| `POSTGRES_USER` (now `warden_app`), `POSTGRES_PASSWORD` | backend, `backend-tools`, `db` role creation | runtime role |
| `MERCHANTHUB_DB_NAME`, `MERCHANTHUB_DB_USER`, `MERCHANTHUB_DB_PASSWORD` | `merchant-hub`, `backend-tools`, `merchant-hub-test` | |
| `MERCHANTHUB_BASE_URL` (`http://merchant-hub:9000`) | backend | origin only, validated at startup |
| `MERCHANTHUB_SERVICE_CREDENTIAL` | `merchant-hub` | at least 32 characters, not a placeholder |

All use `${VAR:?}` in Compose. Placeholders and short secrets fail at startup in both Python services. Admin and runtime passwords must differ from each other. The test database names are fixed constants in the test guards.

## 7. Tests

Tests are limited to meaningful invariants.

### Warden unit (no PostgreSQL)
- `paths.py`: valid and invalid templates (regex characters, wildcards, repeated parameters, trailing slash, too many segments); route signatures; overlap table (equal, literal versus parameter, different lengths, different methods); `validate_request_path` and `resolve` against a table of unsafe inputs (`%2e%2e`, `%2F`, `%00`, `..`, `.`, `//`, backslash, `;`, `?`, `#`, trailing slash, non-ASCII, control characters, overlong, too many segments); parameter extraction; method mismatch; unknown path; disabled endpoint with no fall-through; determinism when endpoints are shuffled; `render_template` rejection cases.
- Schemas: slug, operation ID, destination (userinfo, other host, other port, path, query, redirect-like URLs, `file:`), `auth_config` (wrong ref, extra keys, secret value instead of reference), `resource_context`, `request_schema` (forbidden keywords, oversize).
- Settings: `MERCHANTHUB_BASE_URL` required and validated.
- Scope guards updated (section 8).

### Warden integration (real PostgreSQL, `warden_test`)
- Migration upgrade, downgrade and re-upgrade; table and constraint presence; database rejection of duplicate slug, operation ID, route signature, cross-organization endpoint insert, and out-of-range timeout, bypassing the service layer.
- `RegistryService`: create and read; pagination limits; organization isolation for every method (another organization's ID behaves as missing); immutable fields; disable and re-enable; `updated_at` refresh; ambiguity rejection; two concurrent conflicting endpoint registrations produce one success.
- `lookup`: organization scoping, disabled service, disabled endpoint, unknown service.
- Seed: first run creates one service and eight endpoints, second run changes nothing, a modified record is reported as drift and left untouched, and the CLI exit codes.
- Role isolation (`backend-tools`, admin credentials): warden role cannot connect to `merchanthub` or `merchanthub_test`; MerchantHub role cannot connect to `warden`; neither is superuser or has `CREATEDB` or `CREATEROLE`; `PUBLIC` cannot connect to the application databases; provisioning twice leaves the same state; the provisioning command preserves a row inserted in an existing table.

### MerchantHub (real PostgreSQL, `merchanthub_test`, run in `merchant-hub-test`)
- Authentication: `/health` open; every other route and an unknown path return 401 without or with a wrong token, with identical bodies; the identity header is ignored when the credential is wrong.
- Business routes: ownership for each delegated case in section 4; independent access; inventory and revenue 403 for delegated; invalid ID formats return 422; soft delete behavior.
- Context: correct fields for each seeded order and customer, `refundable_amount_cents` after partial refunds, 0 for cancelled, 404 for missing and deleted.
- Refunds: amount validation matrix (0, negative, float, string, boolean, huge, missing currency, wrong currency, unknown field), duplicate JSON keys, oversize body, bad key format, balance enforcement down to the exact remainder, replay returns the original with no balance change, conflicting replay is 409, ownership checked before replay, 20 concurrent refunds that together exceed the balance never overspend, concurrent same-key requests create one refund.
- Seed idempotency (including `init-schema` run twice); refunds persist across a second seed run.
- Route allowlist test.

## 8. Scope guards
- Warden: a module-level `APPROVED_ROUTES` mapping (empty for new routes in this specification). The test asserts the mounted set equals the foundation set plus approved routes. A second test asserts that no route matching later-spec prefixes (`/gateway`, `/api/v1/*`) is mounted, and that `/api/v1/services` returns the 404 envelope.
- MerchantHub: an `APPROVED_ROUTES` set of ten routes plus `/health`. The test asserts exact equality, and that no `/reset`, `/seed`, `/admin` or `/debug` path exists.

## 9. Risks and decisions
| Item | Handling |
|---|---|
| Superuser at runtime | removed by the role split (section 1) |
| Reading arbitrary environment variables through `secret_ref` | fixed allowlist of one name |
| Destination redirection and SSRF | exact origin match against configured value, origin-only validation, no user-supplied URL construction; dispatch-time recheck and no redirects are gateway requirements |
| Encoded path tricks | resolver rejects `%`, `\`, `.`/`..` segments, empty segments; gateway must use `raw_path` |
| Overlapping templates racing | row lock on the service row plus database unique constraint on signature |
| Shared upstream credential allows identity assertion | documented; private network; header honored only after credential check |
| Context endpoints registered as agent operations | only admins register endpoints, none is registered by the seed; the admin specification should reject a template equal to a context path |
| Registry changes are not audited | accepted gap, closed before routes are mounted |
| Foundation tests change | limited to table set, route allowlist, environment fixtures and compose commands, and recorded |
| Admin password in `backend-tools` | profile-only service, used for provisioning and tests, absent from long-running services |
| Postgres `trust` authentication inside the container for local sockets | unchanged and out of scope; network connections use password authentication |

## 10. Security-sensitive change requirements (recorded)
Changes to `resource_context` and `request_schema` alter what the gateway trusts and validates. Before management routers can change them (Specification 03 or later), each change must be audited and checked against dependent policies. No such path exists in this specification. Registry mutation is limited to the seed and tests.

## 11. Documented exceptions
- MerchantHub uses `init-schema` instead of Alembic (demonstration service). Warden uses Alembic.
- The shared upstream credential is privileged and an accepted MVP limitation.
