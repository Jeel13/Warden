---
inclusion: always
---
# Warden — Product
Warden enables SaaS providers to expose existing REST APIs to external AI agents with constrained, revocable authorization. The security infrastructure is the product; MerchantHub is only a fictional e-commerce demonstration.

## Actors
- Administrator: registers services and agents, defines policies, reviews operations and revokes access.
- Independent external agent: operates under organization-granted permissions.
- Delegated external agent: acts for a customer under explicitly consented permissions.
- Customer: authenticates with the upstream provider and grants or revokes delegation.
- Upstream provider: owns human identities, entitlements, resource ownership and business transactions.

## MVP
One seeded organization; service and endpoint registry; both agent types; opaque credentials; deterministic endpoint, resource, parameter and task authorization; temporary grants; human approvals; revocation; persistent audit; basic admin dashboard; two scripted HTTP clients. MerchantHub uses fictional data and simulated refunds only. Customer identities remain customer-managed.

## Demonstration
Inventory Scout reads inventory but cannot mutate orders. Shopping Assistant reads its customer's order, cannot access another customer's order, can refund $25, and requires approval for $75 under a fresh grant with sufficient budget. Revocation blocks subsequent requests. Concurrent one-time refunds cannot both execute. Use resettable isolated fixtures.

## Priorities
Build the smallest complete vertical slice first. Budget is 16–32 hours across four days. Seed configuration and simplify UI before cutting security checks. OpenAPI import, AI policy drafting, policy simulator and real LLM client are stretch features. MCP, dynamic discovery, internal agents, billing, enterprise SSO, arbitrary upstream onboarding and production multi-tenancy are deferred. No paid services or mandatory LLM dependency. AI may suggest policies but never authorize execution. Do not claim production readiness or describe scripted clients as autonomous LLM agents.
