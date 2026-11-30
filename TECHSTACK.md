# Persyst — Tech Stack

| | |
|---|---|
| **Status** | Draft v0.1 — pre-build. Pin exact versions when scaffolding. |
| **Date** | 2026-11-30 |
| **Related** | [ARCHITECTURE.md](ARCHITECTURE.md) · [PRD.md](PRD.md) · [CLAUDE.md](CLAUDE.md) |

Guiding rule: **boring, well-documented, widely used.** Each choice below has one pick and a one-line reason. Alternatives are listed only where a real fork exists.

---

## Backend (Python)

| Concern | Choice | Why |
|---|---|---|
| Language | **Python 3.12+** | Best ecosystem for DB drivers, SQL parsing and LLM SDKs (and the brief's choice) |
| Package/env manager | **uv** | Fast, lockfile (`uv.lock`), replaces pip/venv/pip-tools |
| Web framework | **FastAPI** + **uvicorn** | Async, Pydantic-native, auto OpenAPI (frontend types are generated from it) |
| Validation / settings | **Pydantic v2**, **pydantic-settings** | Config models double as JSON Schema for the connector forms |
| ORM (control plane) | **SQLAlchemy 2.x (async)** + **asyncpg** | Typed ORM; same library is also used for customer SQL sources |
| Migrations | **Alembic** | Standard with SQLAlchemy; RLS policies live in migrations |
| SQL parsing / validation | **sqlglot** | Multi-dialect AST (Postgres, MySQL, T-SQL, DuckDB): allowlists, LIMIT injection, re-rendering |
| Customer DB drivers | **asyncpg** (Postgres), **asyncmy** or **aiomysql** (MySQL), **PyMongo async API** (MongoDB), **aioodbc/pyodbc** (MSSQL, P1) | Native async drivers behind SQLAlchemy where possible. Motor is being superseded by PyMongo's async API |
| File querying | **DuckDB** + **pyarrow** / **openpyxl** (XLSX → Parquet) | In-process SQL over tenant files, no extra infra |
| HTTP client | **httpx** | Async; custom transport for SSRF IP pinning |
| MCP client (P1) | Official **`mcp` Python SDK** | Streamable HTTP client, `tools/list` / `tools/call` |
| LLM | **`openai` Python SDK** behind our `LLMProvider` interface | Default provider per brief; adapter allows swapping |
| Token counting | **tiktoken** (estimates) + provider-reported usage (source of truth) | Pre-flight budgeting vs. billing accuracy |
| Background jobs | **arq** (Redis) | Async-native, small, fits FastAPI. (Celery if we ever need complex routing.) |
| Cache / rate limit / locks | **Redis 7** via **redis-py (asyncio)** | Rate limits, semaphores, schema cache, queue |
| Auth | Own implementation: **argon2-cffi** (passwords), **PyJWT** (short access tokens), httpOnly cookies, rotating refresh tokens in DB; **pyotp** for MFA (P1) | One source of truth in the backend; no NextAuth split-brain |
| Crypto | **cryptography** (AES-256-GCM) + **AWS KMS** (boto3) for DEK wrapping; local KEK file in dev | Envelope encryption per tenant |
| Logging | **structlog** (JSON) with scrubber processor | Structured, redactable |
| Tracing/metrics | **OpenTelemetry** SDK (FastAPI, SQLAlchemy, httpx, redis instrumentations) | Vendor-neutral |
| Errors | **Sentry** SDK | Fast triage |
| Lint / format / types | **ruff** (lint + format), **mypy** (strict on `core/`, `connectors/guards/`) | Fast, one tool for lint and format |
| Tests | **pytest**, **pytest-asyncio**, **testcontainers**, **respx** (httpx mocks), **hypothesis** (validator fuzzing), **Locust** (load) | Real DBs in tests; fuzz the security-critical guards |

## Frontend (TypeScript)

| Concern | Choice | Why |
|---|---|---|
| Framework | **Next.js (App Router)** + **React** + **TypeScript (strict)** | Brief's choice; good DX; SSR for the shell, client components for chat |
| Package manager | **pnpm** | Fast, strict |
| Styling / components | **Tailwind CSS** + **shadcn/ui** (Radix primitives) | Accessible primitives, owned code, fast to build admin UIs |
| Icons | **lucide-react** | Pairs with shadcn |
| Server state | **TanStack Query** | Caching, retries, invalidation for CRUD screens |
| API types | **openapi-typescript** + **openapi-fetch**, generated from FastAPI's OpenAPI | End-to-end type safety without hand-written clients |
| Forms | **react-hook-form** + **zod** | Standard combo |
| Dynamic connector forms | **@rjsf/core** (react-jsonschema-form) with a custom shadcn theme, **or** a thin in-house JSON-Schema → shadcn renderer | Forms come from backend `config_model` JSON Schema. Start in-house if the schemas stay simple (likely); RJSF if they grow |
| Tables | **TanStack Table** (+ virtualization via **TanStack Virtual**) | Result grids up to 1,000 rows, schema-tree lists |
| Charts (P1) | **Recharts** | Simple bar/line auto-charts |
| Streaming | Native `fetch` + `ReadableStream` SSE parser (or **@microsoft/fetch-event-source**) | POST + SSE with cookies |
| Markdown in answers | **react-markdown** + **remark-gfm** (no raw HTML) | Safe rendering of LLM text |
| SQL display | **shiki** (read-only highlight) | Lightweight; no editor needed in MVP |
| Lint / format | **ESLint** + **Prettier** (or **Biome**) | Pick one at scaffold time; Biome if we want a single fast tool |
| Tests | **Vitest** + **Testing Library**; **Playwright** for E2E | Standard |

Auth in the frontend: no NextAuth. The Next.js app calls the FastAPI API with cookies (same parent domain, e.g. `app.persyst.io` + `api.persyst.io`, or a Next.js rewrite proxy `/api/* → api`). Middleware only checks for the presence of a session cookie for redirects. Real authz is always in the API.

## Data & infrastructure

| Concern | Choice | Why |
|---|---|---|
| Control-plane DB | **PostgreSQL 16+** (RDS Multi-AZ in prod) | RLS, JSONB, mature |
| Cache/queue | **Redis 7** (ElastiCache) | |
| Object storage | **S3** (SSE-KMS); **MinIO** locally | Tenant file uploads |
| Secrets/keys | **AWS KMS** (tenant DEK wrapping), **AWS Secrets Manager** (platform secrets) | Managed, auditable |
| Containers | **Docker** (multi-stage, non-root, distroless/slim) | |
| Local dev | **Docker Compose**: control-plane Postgres, Redis, MinIO, plus **sample customer DBs** (Postgres, MySQL, Mongo) seeded with demo data | Lets us demo multi-tenant end-to-end locally |
| Hosting | **AWS ECS Fargate** (web, api, worker) behind **ALB**; **NAT Gateway + Elastic IP** for stable egress | Simple ops; stable IPs for customer allowlisting |
| IaC | **Terraform** | |
| CI/CD | **GitHub Actions**: lint → typecheck → unit → integration (testcontainers) → build images → deploy staging → manual promote to prod | |
| Dependency hygiene | **Renovate** or Dependabot; **Trivy** image scan; **gitleaks** secret scan | |
| Observability backend | **Grafana Cloud** (OTel traces/metrics/logs) **or** Datadog; **Sentry** | Decide by budget; OTel keeps it swappable |
| Email | **AWS SES** (or Postmark) | Invites, password reset |

## LLM

| Concern | Choice |
|---|---|
| Provider (default) | **OpenAI** via the **Responses API** with function tools (Chat Completions adapter acceptable) |
| Models | Configured by env: `LLM_MODEL_PRIMARY` (strong tool-calling model) and `LLM_MODEL_LIGHT` (titles, summaries). **Check current model IDs and pricing on OpenAI's site when scaffolding**; don't hard-code names from the brief. |
| Cost table | `llm/pricing.py` keyed by model ID, updated manually; usage from API responses |
| Provider portability | `LLMProvider` protocol allows Azure OpenAI (data-residency asks), Anthropic, or self-hosted later, per tenant if needed |

## Deliberately **not** in the MVP

| Thing | Why not (yet) |
|---|---|
| LangChain / LangGraph / Agents SDK | Our loop is about 150 lines; frameworks add abstraction and debugging cost. Revisit for multi-step planning. |
| Vector DB (pgvector / Pinecone / Weaviate) | RAG is Phase 2. When needed, start with **pgvector** in the control-plane Postgres, with a per-tenant RLS filter. |
| Kubernetes | Fargate is enough for 5 tenants |
| Microservices / Kafka | Modular monolith + Redis queue |
| HashiCorp Vault | KMS envelope encryption gives the same guarantee with less ops |
| GraphQL | REST + generated types is simpler |

## Proposed repository layout

```
persyst/
├── CLAUDE.md  PRD.md  ARCHITECTURE.md  TECHSTACK.md
├── backend/
│   ├── pyproject.toml  uv.lock  alembic.ini
│   ├── app/            (modules per ARCHITECTURE.md §3)
│   └── tests/          unit/ integration/ conformance/ isolation/ redteam/ evals/
├── frontend/
│   ├── package.json  pnpm-lock.yaml
│   └── src/app/        (auth)/ (app)/chat (app)/connectors (app)/settings (platform)/admin
│       src/components/ src/lib/api (generated client)
├── infra/
│   ├── docker-compose.yml   seed/ (sample customer DBs)
│   └── terraform/
└── .github/workflows/
```
