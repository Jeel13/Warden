---
inclusion: always
---
# Technology and engineering conventions
- Python 3.12, FastAPI, Pydantic v2, HTTPX, SQLAlchemy 2, Alembic, PostgreSQL; use psycopg 3 async driver and AsyncSession consistently.
- React, TypeScript, Vite, Tailwind CSS; shadcn/ui and Recharts optional. Use polling for audit updates initially.
- Docker Compose for local orchestration. No Redis, Kubernetes, queue or paid cloud dependency in MVP.
- Pytest, pytest-asyncio and Hypothesis. Integration tests must use PostgreSQL for transactional behavior.
- Use UUIDs, timezone-aware UTC timestamps, integer cents for money, explicit enums, typed request/response schemas, strict validation for security-sensitive input. Pin compatible dependencies in lockfiles or requirements.
- Use migrations rather than runtime create_all in deployed environments. Separate configuration from code; provide .env.example with placeholders only. Never commit secrets.
- Reuse an HTTPX AsyncClient with bounded timeouts and redirects disabled. Use explicit transaction boundaries; never hold a database transaction open across upstream network calls.
- Return stable reason codes and request IDs. Keep internal exception details out of external responses.
- Prefer small testable functions, dependency injection at external boundaries, and explicit interfaces. Avoid speculative abstractions.
- Local development should work without an LLM. Any optional AI feature must validate generated policy schemas and require administrator activation.
