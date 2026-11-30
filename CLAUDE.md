# CLAUDE.md — Persyst

Notes for Claude (and humans) working in this repo. Keep this file short and current. Details live in the linked docs.

## What this is

**Persyst** is a multi-tenant SaaS that lets each customer company connect its own data sources (Postgres, MySQL, MongoDB, CSV/Excel; later REST, MCP, Slack/Jira…) and lets its employees ask questions in plain English through a chat UI. The LLM turns each question into a **validated, read-only** query against that tenant's own sources. The answer comes back with the executed query and the result table shown.

**MVP target:** 4–5 pilot companies on one deployment, plus a self-serve **Connector UI** that tenant admins use to connect sources, choose exposed tables/columns, and grant access.

## Status

- **Pre-build.** Planning docs only; no code yet. Don't scaffold or build unless asked.
- Original input: `Multi-Tenant AI-Driven Data Access Platform.pdf`, a ChatGPT-generated design brief. Our docs refine it and correct it in places (see ARCHITECTURE.md §14).

## Doc map

| File | Read it for |
|---|---|
| [PRD.md](PRD.md) | Users, journeys, requirements (P0/P1/P2), **Connector UI spec (§7)**, metrics, milestones M0–M5, open questions |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Modules, tenancy/RLS, connector SDK, SQL safety pipeline, SSRF guard, chat loop, data model, API, deployment |
| [TECHSTACK.md](TECHSTACK.md) | Library choices + repo layout |

## Non-negotiable invariants (check every change against these)

1. **Tenant comes from the session, never from client input.** No endpoint accepts `tenant_id` in the body, query or path for tenant-scoped data.
2. **Every tenant-owned table has `tenant_id` + an RLS policy** (`ENABLE` + `FORCE`). The app DB role is not the table owner. A missing `app.tenant_id` must fail closed.
3. **The LLM is untrusted.** SQL/tool args are validated in code (sqlglot AST: single SELECT, allowlisted tables, hidden columns blocked, function denylist, LIMIT clamped), then executed in a **read-only transaction with a statement timeout**. Never execute the raw LLM string; execute the re-rendered AST.
4. **No writes to customer systems** in the MVP: no DML/DDL, no POST/PUT/DELETE tools, MCP tools only when an admin enables them.
5. **Every customer-supplied host/URL goes through the SSRF guard** (DB hosts included): resolve, deny private/loopback/link-local/metadata/VPC ranges, pin the IP.
6. **Secrets**: envelope-encrypted (per-tenant DEK, KMS-wrapped), write-only in the API, never logged, never in prompts, never in error messages.
7. **Numbers shown to users come from execution results**, not LLM text. The UI renders result tables from `tool_executions`.
8. **No result values in logs.** Use the structlog scrubber. Logs carry ids and metadata only.
9. Platform admins can see tenant **metadata/usage only**, never message content or query results.
10. Caches, pools, Redis keys, S3 paths are all **keyed by tenant_id**.

## Planned layout & conventions

- `backend/` Python 3.12, FastAPI, SQLAlchemy 2 async, Alembic, uv, ruff, mypy, pytest.
- `frontend/` Next.js App Router, TS strict, Tailwind + shadcn/ui, TanStack Query, API client generated from FastAPI OpenAPI (don't hand-write API types).
- `infra/` Docker Compose (control-plane PG, Redis, MinIO, sample customer PG/MySQL/Mongo), Terraform (AWS ECS Fargate, RDS, ElastiCache, S3, KMS, NAT with static egress IP).
- New connector = new folder in `backend/app/connectors/types/<type>/` implementing the `Connector` ABC, and it **must pass the conformance suite**. Its form comes from `config_model` / `secret_model` JSON Schema, so it usually needs no frontend code.
- Routers stay thin; logic lives in module services. Connectors never import from `chat`/`api`.
- API routes are under `/api/v1`; chat streams over SSE (`delta`, `tool_started`, `tool_result`, `done`, `error`).
- LLM access goes only through `llm.LLMProvider`. Model IDs come from env (`LLM_MODEL_PRIMARY`, `LLM_MODEL_LIGHT`), never hard-coded. Verify current OpenAI model names when building; the PDF's names are unreliable.

## Commands

_TBD once scaffolded._ Expected: `uv run pytest`, `uv run ruff check`, `uv run alembic upgrade head`, `pnpm dev`, `pnpm test`, `docker compose -f infra/docker-compose.yml up`.

## Testing must-haves

- Cross-tenant isolation suite (tenant A session vs. tenant B ids → 404; DB without tenant ctx → error).
- SQL validator corpus + hypothesis fuzzing; red-team prompt corpus → zero non-SELECT executions.
- SSRF corpus (169.254.169.254, 10/8, ::1, DNS rebinding, decimal/octal IPs).
- Connector conformance on testcontainers.
- Agent tests with a mocked LLMProvider; nightly eval with the real model.

## Open questions (from PRD §12, so don't assume answers)

Which sources the pilots actually use (MSSQL? Snowflake?), whether their DBs are publicly reachable (SSH tunnel/agent needed?), whether result rows may go to OpenAI, hosting region/compliance, login method (password vs magic link vs SSO), whether "Persyst" is the product name.

## Glossary

Tenant = customer company · Source = one configured connection · Connector type = implementation (`postgres`) · Exposure = allowlisted tables/columns the AI may use · Tool = LLM-callable function generated per source · Control plane = Persyst's own DB.
