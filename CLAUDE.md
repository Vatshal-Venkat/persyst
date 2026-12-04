# CLAUDE.md — Persyst

Notes for Claude (and humans) working in this repo. Keep this file short and current. Details live in the linked docs.

## What this is

**Persyst** is a multi-tenant SaaS. Each company **connects any of its tools** (SQL databases and warehouses, MongoDB, SaaS apps like Jira, custom/internal REST APIs, remote MCP servers, CSV/Excel) and its employees ask questions in plain English through a chat UI. The LLM turns each question into **validated, read-only** calls against that tenant's connections. Answers show the executed query/call and the real result table.

**MVP:** 4–5 tenants on one deployment. **We (the Persyst team) are the pilot users.** The self-serve **Connector UI** is the main admin surface. If a tool isn't in the catalog, a tenant can add it via **Custom REST / Custom MCP / Other SQL** and **request it**, which notifies our team (Slack + email + admin queue).

## Status

- **Backend M0 done (2026-11-30):** FastAPI foundation in `backend/`: registration with Tenant ID, login, sessions/refresh/CSRF, invites, user management, password + Tenant ID recovery, audit log, RLS.
- **Backend M1 done (2026-11-30):**
  - Connector framework: engines plus YAML presets in `app/connectors/presets/`.
  - SQL engine with Postgres and MySQL drivers; staged test, privilege check, discovery with drift diff.
  - Envelope-encrypted secrets (`app/core/crypto.py`, `app/sources/keyring.py`) and the SSRF guard (`app/connectors/guards/network.py`).
  - Exposure allowlist with hidden columns and PII flags; per-source access.
  - Connector requests with team notification and in-app notifications.
  - Platform console on its own DB role (`persyst_platform`).
  - 132 tests green. MySQL is only unit-tested because there's no MySQL server locally.
- **Backend M2 done (2026-11-30):** chat.
  - SQL validator: `app/connectors/guards/sql_validator.py`, sqlglot-based, 44 tests.
  - Read-only execution: `SqlEngine.run_query`, with a READ ONLY txn, statement timeout and row cap.
  - Agent loop: `app/chat/agent.py`, with tools `<slug>__list_tables` / `__describe_table` / `__run_sql`, plus `set_interpretation` and `ask_clarifying_question`.
  - SSE streaming, conversations, result rows encrypted at rest, paging and CSV export (formula-injection safe), usage/quota/rate limits.
  - LLM behind `app/llm/base.LLMProvider`: OpenAI Chat Completions adapter, `ScriptedProvider` for tests.
  - 197 tests green. Real-model chat not exercised yet (no API key on this machine).
- **Backend M3 done (2026-12-01):** universal connectors.
  - Engines: `rest` (presets `jira`, `github`, `custom-rest` with OpenAPI import + manual endpoints), `mcp` (Streamable HTTP; `custom-mcp`, `github-mcp`), `document` (`mongodb`, `mongodb-atlas`), `files` (`file-upload`: CSV/XLSX → Parquet → DuckDB).
  - Shared core: `sdk.ToolEngine` / `SqlQueryEngine`, `guards/http.py` (SSRF-guarded httpx: pinned IP, no redirects, size cap), `guards/args.py` (JSON Schema check of every model tool call), preset `spec` / `field_labels` / `required_fields`, exposure `fingerprint` + `confirm` (drift gate for MCP tools and confirmed objects).
  - Chat: OpenAI **Responses API** provider (`app/llm/openai_responses.py`, `store=false`, encrypted reasoning replayed between tool rounds); model `gpt-6.2-sol`. Chat Completions adapter kept behind `PERSYST_OPENAI_API_STYLE=chat_completions`.
  - 587 tests green. MongoDB is fake-client tested only (no server locally).
- **M3 security review fixes (2026-12-01):** whole-row/nameless column access blocked in the SQL validator; JSON Schema never fetches remote `$ref`s; Mongo hidden fields are an allowlist projection; DuckDB only loads exposed/visible columns; drift re-approval + stale-view (`fingerprint`) checks; credentials cleared when a source's destination changes; ASGI body-size limit; JQL backslash escapes rejected.
- **M4 built (2026-12-01):** SQL Server (`mssql` profile, python-tds, `sqlserver`/`azure-sql`), Snowflake and BigQuery engines (dry-run cost cap), beta presets Confluence/Slack/HubSpot/Notion, real-model eval suite (`uv run python -m evals.run`: 87% accuracy, red-team 17/17), `/api/v1/metrics` (opt-in), `scripts/load_test.py`, `docs/OPERATIONS.md`. Untested against live SQL Server/Snowflake/BigQuery/SaaS accounts.
- 867 backend + 46 frontend tests green.
- **Next candidates:** live checks with real accounts, master-key rotation + KMS provider, S3 file store, retention purge job, background worker (health checks, schema sync), pool manager.
- **Frontend built (2026-11-30):** `frontend/` Vite + React 19 SPA per FRONTEND_LOOK.md.
  - Covers every flow: auth, chat (SSE), and Connect (catalog, wizard, source detail, requests, people, usage, audit), plus the platform console.
  - three.js metaball orbs (lazy-loaded, SVG fallback), GSAP, Lenis.
  - 28 Vitest tests. Verified in a real browser against the live API in demo mode.
  - Uses npm, not pnpm (pnpm isn't installed).
- Origin: `Multi-Tenant AI-Driven Data Access Platform.pdf` (ChatGPT-generated brief). Our docs refine and correct it (ARCHITECTURE.md §14).

## Doc map

| File | Read it for |
|---|---|
| [PRD.md](PRD.md) | Identity/Tenant ID (§5), connector strategy + catalog + request flow (§6), journeys, requirements, **Connector UI spec (§9)**, milestones M0–M5, decisions log (§14) |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Modules, tenancy/RLS + pre-auth functions, engines/presets (§5.1a), SQL profiles, REST & MCP engines, request flow (§5.7), chat loop, data model, API, deployment |
| [TECHSTACK.md](TECHSTACK.md) | Library choices + repo layout |
| [FRONTEND_LOOK.md](FRONTEND_LOOK.md) | **Owner's frontend design spec** (tokens, components, motion) + how it maps to Persyst screens |

## Settled product decisions (2026-11-30)

- **Connect anything:** a few code **engines** (sql, document, rest, mcp, files; graphql P1) plus declarative **YAML presets** per tool (Jira, Snowflake, Supabase…). New tool = usually one preset + fixture test, not new code. MVP SaaS presets: Jira, GitHub (both token auth).
- **Auth:** self-registration → system-generated **Tenant ID** (`XXXX-XXXX`, Crockford base32, unique, immutable). Company names may repeat. **Login = Tenant ID + username + password.** Username is unique **per tenant** (pending final user confirmation). Registrant becomes tenant admin; others join by invite or admin-created account.
- **Network:** customers allowlist our static egress IPs. SSH tunnel is P1; the on-prem agent is **post-MVP**.
- **No data/compliance restrictions** for MVP (pilots are us); full capped results may go to the LLM.
- **Hosting:** AWS **us-east-1**, ECS Fargate, RDS Postgres, ElastiCache, S3, KMS.
- **Read-only** everywhere in the MVP.

## Non-negotiable invariants (check every change against these)

1. **Tenant comes from the session, never from client input.** Pre-auth flows (register/login/recovery) use only the dedicated `SECURITY DEFINER` functions.
2. **Every tenant-owned table has `tenant_id` + RLS** (`ENABLE` + `FORCE`); the app role isn't the owner; a missing `app.tenant_id` fails closed.
3. **The LLM is untrusted.** Validate every tool call in code: SQL via sqlglot AST (single SELECT, allowlisted tables, hidden columns blocked, function denylist, LIMIT clamped; execute the re-rendered AST in a read-only txn with a timeout); Mongo pipeline denylist; REST params against schema with a fixed base host; MCP args against `inputSchema`.
4. **No writes to customer systems:** no DML/DDL; REST = GET, plus POST only when the admin marks it read-only; MCP tools off by default, with non-`readOnlyHint` tools needing explicit admin confirmation; tool drift never auto-enables.
5. **SSRF guard on every customer-supplied host/URL** (DB hosts, API base URLs, MCP URLs, OpenAPI URLs): resolve, deny private/loopback/link-local/metadata/VPC, pin the IP.
6. **No raw connection URLs** from users. Only vetted SQL dialect profiles. No stdio MCP.
7. **Secrets** envelope-encrypted (per-tenant DEK via KMS), write-only in the API, never logged, never in prompts or errors.
8. **Numbers shown to users come from execution results** (`tool_executions`), not LLM text.
9. **No result values in logs**; platform admins see metadata/usage only; notifications carry tenant name + Tenant ID only.
10. Caches, pools, Redis keys, S3 paths are **keyed by tenant_id**.
11. Auth errors are generic; never reveal whether a Tenant ID or username exists.

## Planned layout & conventions

- `backend/` Python 3.12, FastAPI, SQLAlchemy 2 async, Alembic, uv, ruff, mypy, pytest.
  - Engines: `app/connectors/engines/<engine>/`. Presets: `app/connectors/presets/<id>.yaml`, each with a fixture test.
  - Every engine must pass the shared **conformance suite**.
- `frontend/` **Vite + React 19 + TS strict SPA, plain CSS with design tokens, `motion`, no UI library, no Tailwind.** Follow **[FRONTEND_LOOK.md](FRONTEND_LOOK.md)** exactly: strict monochrome (black, white, five grays), 1px hairlines, 2px corners, no shadows/fills/colours, a single gradient (composer fade), thinking orbs as the signature element. Every screen (auth, connectors, usage, admin) uses the same language, not just chat. Typed fetch client from OpenAPI types plus mock data. Connector forms are rendered from catalog JSON Schema by our own `SchemaForm`.
- `infra/` Docker Compose (control-plane PG, Redis, MinIO, sample PG/MySQL/MSSQL/Mongo, WireMock Jira, sample OpenAPI + MCP servers); Terraform for AWS.
- Routers stay thin; logic lives in module services; connectors never import from `chat`/`api`.
- `/api/v1`; chat over SSE (`delta`, `tool_started`, `tool_result`, `done`, `error`).
- LLM only via `llm.LLMProvider`; model IDs from env; verify current OpenAI model names when building.

## Commands

From `backend/` (see backend/README.md):
- `uv run python scripts/dev_db.py` starts embedded Postgres 16 (pgserver; no Docker on this machine) and writes `.env`.
- `uv run alembic upgrade head`, then `uv run uvicorn app.main:create_app --factory --reload`.
- `uv run pytest -q` (creates its own throwaway DB), `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy app`.
- Python is pinned to 3.12 (pgserver has no 3.13 wheels).
- `PERSYST_LLM_PROVIDER=demo` gives canned, clearly labelled answers that run the real query pipeline; it's refused in prod. Use it for UI work without a key.

From `frontend/` (see frontend/README.md):
- `npm run dev` (proxies `/api` to :8000), `npm test`, `npm run typecheck`, `npm run build`.
- After API changes: `uv run python scripts/export_openapi.py` (backend), then `npm run gen:api`.

Frontend conventions:
- Colours only via tokens; status = orb fill + word.
- No raw HTML from model text (`lib/markdown.tsx`).
- `useAction.run()` resolves `undefined` on error, so check its return value, not `.error`, right after awaiting.
- Lazy-load admin/staff pages but keep layouts eager, so the top bar never unmounts.

Backend conventions learned in M0:
- Services commit explicitly before returning.
- Never `rollback()` and then read ORM objects, because rollback expires them and causes MissingGreenlet.
- Pre-auth flows use compound tokens `<tenant>.<row>.<secret>` so they can bind the tenant and then query under RLS.
- Migrations are hand-written; `tests/test_migrations.py` fails if models drift from them.
- Three DB roles:
  - `persyst_owner`: migrations, BYPASSRLS.
  - `persyst_app`: the API, under RLS.
  - `persyst_platform`: the staff console; no tenant-table grants, only `persyst_platform_*` SECURITY DEFINER functions.
- Tenant-free tables (`connector_request_groups`, `platform_admins`) are never granted to the app role.
- Never call a customer system inside an open DB transaction: load and decrypt, `commit()`, do network I/O, then re-read with `populate_existing=True` and write.
- Chat streams from its own DB session inside the generator; never use the request-scoped session in a StreamingResponse. Tool executions and usage are committed one at a time via `DbRecorder`.
- SSE events: `message`, `notice`, `step{phase}`, `understood_as`, `delta`, `tool_started`, `tool_result`, `tool_error`, `clarify`, `done`, `error`. Step phases map to orb moods in FRONTEND_LOOK.md A2.
- Chat needs `PERSYST_OPENAI_API_KEY` and `PERSYST_LLM_MODEL_PRIMARY` (note the `PERSYST_` prefix; a plain `OPENAI_API_KEY` is ignored); without them the API answers 503 `llm_not_configured`. Current OpenAI models only do tool calling via the Responses API (the default style).
- The dev Postgres dies whenever its terminal closes or the machine sleeps/reboots; the API then fails with "Connect call failed (127.0.0.1, <port>)". Just re-run `dev_db.py`: it clears the stale `postmaster.pid`, waits out crash recovery (longer than pg_ctl's 10s), and rewrites `.env` with the new port. Then restart uvicorn (it reads `.env` only at startup). `dev_db.py --stop` before closing avoids the recovery wait.
- Non-SQL engines implement `sdk.ToolEngine` (`build_tools` + `call_tool`); chat validates args against the tool's JSON Schema before the engine runs, and engines enforce scope (exposed repos/projects/collections) themselves. All customer HTTP goes through `guards.http.guarded_client`.
- MCP tools and objects needing confirmation are only offered while the exposure's `fingerprint` matches the current snapshot; a changed tool shows `needs_review` until the admin re-saves.
- New connector: write a preset YAML (startup validation fails fast on mistakes). New engine: implement `connectors.sdk.Engine` and register it in `connectors/engines/__init__.py`.
- Login and lookup forms take plain strings for email. Only registration and invite fields use `EmailStr`, which rejects reserved TLDs like `.local`/`.test`.
- `scripts/create_platform_admin.py` creates staff logins.
- `dev_db.py` seeds the `demo_shop` customer DB (user `demo_reader` / `demo-reader-pw`, sslmode `disable`).

## Testing must-haves

Cross-tenant isolation suite · SQL validator corpus + hypothesis fuzzing per dialect · red-team prompt corpus (zero writes) · SSRF corpus (metadata IP, RFC 1918, ::1, DNS rebinding, decimal/octal IPs) · engine conformance on testcontainers · preset fixture tests · auth enumeration/lockout tests · agent tests with a mocked LLMProvider + nightly real-model evals.

## Still open

Username uniqueness per tenant vs. global (plan: per tenant) · Slack channel/email for team notifications · product name/domain · default monthly token quota.

## Glossary

Tenant ID = system-generated company login code · Engine = code for a family of systems · Preset = YAML catalog entry on an engine · Source = one configured connection · Exposure = allowlisted tables/columns/projects/operations/tools · Tool = LLM-callable function from a source's exposure · Control plane = Persyst's own DB.
