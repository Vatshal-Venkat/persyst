# Persyst — Tech Stack

| | |
|---|---|
| **Status** | Draft v0.2 — pre-build. Pin exact versions when scaffolding. |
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
| Customer DB drivers (SQL engine profiles) | **asyncpg** (Postgres family), **asyncmy** (MySQL/MariaDB), **aioodbc** + MS ODBC Driver 18 (SQL Server), **snowflake-connector-python**, **google-cloud-bigquery**; P1: **oracledb** (thin mode), **redshift_connector**, **clickhouse-connect**, **databricks-sql-connector** | Official/most-used driver per system. Sync-only drivers run in a bounded threadpool |
| Document engine | **PyMongo async API** (MongoDB) | Motor is being superseded by PyMongo's async API |
| REST engine | **httpx** + **openapi-spec-validator** / **prance** (OpenAPI parse + `$ref` resolve) + **jsonschema** (param validation) + **jsonpath-ng** (result mapping) | Generic HTTP tools from presets, OpenAPI imports or manual definitions |
| Presets | **YAML** (ruamel.yaml / PyYAML safe_load) validated against a JSON Schema at startup and in CI | New SaaS tools without new code |
| OAuth (P1) | **Authlib** | Auth-code + refresh flows for Atlassian, Google, Slack, GitHub, HubSpot, Salesforce, MCP OAuth |
| SSH tunnel (P1) | **asyncssh** | Bastion transport for private DBs |
| Notifications | **SES** (boto3) for email; Slack **incoming webhook** via httpx | Connector requests, registrations, quota alerts |
| File querying | **DuckDB** + **pyarrow** / **openpyxl** (XLSX → Parquet) | In-process SQL over tenant files, no extra infra |
| HTTP client | **httpx** | Async; custom transport for SSRF IP pinning |
| MCP client (**P0**) | Official **`mcp` Python SDK** | Streamable HTTP client, `initialize` / `tools/list` / `tools/call`; remote servers only (no stdio in MVP) |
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
The look, feel and component rules are defined in **[FRONTEND_LOOK.md](FRONTEND_LOOK.md)** (owner's spec). This table follows it: **no UI library, no Tailwind, plain CSS with design tokens.**

| Concern | Choice | Why |
|---|---|---|
| Build / framework | **Vite** + **React 19** + **TypeScript (strict)**, single-page app | Owner's spec; no SSR needed for an authenticated app |
| Package manager | **npm** (pnpm isn't installed on the dev machine; switching later is trivial) | Lockfile committed |
| Styling | **Plain CSS files + CSS variables** (`tokens.css`, `global.css`, `app.css`, component CSS beside each component) | Owner's spec: strict monochrome token system; no Tailwind, no component library |
| Animation | **motion** (`motion/react`) | `layoutId` sliding pill, block rise-ins, disclosure height animation |
| 3D / shaders | **three.js** (lazy-loaded) | Thinking orbs as a metaball shader (owner addition) |
| Choreography | **GSAP** | Mood glides, hairline draw-ins, timeline bars, count-ups (owner addition) |
| Smooth scroll | **Lenis** | Main scroll areas (owner addition) |
| Fonts | **@fontsource-variable/inter**, **@fontsource-variable/jetbrains-mono** | Self-hosted, no external font requests |
| Icons | Small in-house set of inline SVG icons (stroke = `currentColor`, 1px–1.5px) | Monochrome; avoids a dependency that brings its own visual style |
| Routing | **React Router** | Multiple areas: auth pages, chat, connectors, usage, platform admin |
| API client | **openapi-typescript** (types generated from FastAPI's OpenAPI) + a small hand-written `fetch` wrapper, wired to the real API (backend existed before the UI, so no mock layer); backend `PERSYST_LLM_PROVIDER=demo` covers UI work without an LLM key | Type-safe end to end |
| Server state | Small custom hooks (`useResource`, `useMutation`) over the client | Keep deps minimal; add TanStack Query only if caching/invalidation pain appears |
| Forms | Controlled components + a tiny validation helper; JSON-Schema → form renderer built in-house in the same design language | Connector wizard forms come from the backend `config_model` JSON Schema; no RJSF (it brings its own UI) |
| Tables | In-house table component (sticky header, "Load more" paging; windowing only if needed) | Result tables up to 1,000 rows; spec's table look |
| Markdown in answers | In-house `lib/markdown.tsx`: tiny subset (paragraphs, lists, pipe tables, **bold**, `code`) rendered as React elements, **never raw HTML** | Owner's spec; also safe against injected HTML in LLM output |
| Thinking orbs | SVG + `requestAnimationFrame` physics loop + goo filter (`ThinkingOrbs`, `moods.ts`) | Signature element; no library |
| Streaming | Native `fetch` + `ReadableStream` SSE parser | POST + SSE with cookies |
| Charts (P1) | Hand-rolled monochrome SVG bar/line (or Recharts restyled to tokens only) | Must stay inside the monochrome token palette |
| Code display | Plain mono `<pre>` in a hairline box (no colour syntax highlighting; the palette is monochrome) | Spec |
| Lint / format | **ESLint** + **Prettier** (or **Biome**) | Pick at scaffold time |
| Tests | **Vitest** + **Testing Library** (markdown, answer card, toggle, wizard form renderer); **Playwright** for E2E | Spec + our E2E needs |

Auth in the frontend: the SPA and API are served **same-origin** (CloudFront: `/*` → S3 static build, `/api/*` → ALB → FastAPI), so cookies are first-party and no CORS is needed. The SPA only checks `GET /api/v1/me` to decide between redirecting to login and showing the app. Real authz is always in the API. `localStorage` holds only UI conveniences (theme, remembered Tenant ID), wrapped in try/catch.

## Data & infrastructure

| Concern | Choice | Why |
|---|---|---|
| Control-plane DB | **PostgreSQL 16+** (RDS Multi-AZ in prod) | RLS, JSONB, mature |
| Cache/queue | **Redis 7** (ElastiCache) | |
| Object storage | **S3** (SSE-KMS); **MinIO** locally | Tenant file uploads |
| Secrets/keys | **AWS KMS** (tenant DEK wrapping), **AWS Secrets Manager** (platform secrets) | Managed, auditable |
| Containers | **Docker** (multi-stage, non-root, distroless/slim) | |
| Local dev | **Docker Compose**: control-plane Postgres, Redis, MinIO, plus **sample customer systems** (Postgres, MySQL, SQL Server, Mongo with seed data; **WireMock** mock Jira from recorded fixtures; a sample OpenAPI service; a sample MCP server built with the `mcp` SDK) | Lets us demo multi-tenant, multi-connector flows locally without real accounts |
| Region | **AWS us-east-1** | Lowest latency to OpenAI, widest service availability, lowest cost |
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
│   ├── app/            (modules per ARCHITECTURE.md §3; presets in app/connectors/presets/*.yaml)
│   └── tests/          unit/ integration/ conformance/ isolation/ redteam/ evals/
├── frontend/
│   ├── package.json  pnpm-lock.yaml
│   ├── vite.config.ts  index.html
│   └── src/
│       styles/         tokens.css global.css app.css
│       routes/         auth/ (register, login, forgot, accept-invite) chat/ connectors/ usage/ settings/ platform/
│       components/     TopBar RolePill StatusOrb ThinkingOrbs(+moods.ts) EmptyState Conversation AnswerCard
│                       Disclosure details/(Table Code Documents Timeline) Composer ThemeToggle HistoryMenu
│                       SchemaForm Stepper HairlineTable …   (each with its own .css beside it)
│       lib/            api/ (generated types + fetch client + mocks/) markdown.tsx sse.ts
│       icons/          inline SVG icons
├── infra/
│   ├── docker-compose.yml   seed/ (sample customer DBs, mock Jira fixtures, sample OpenAPI + MCP servers)
│   └── terraform/
└── .github/workflows/
```
