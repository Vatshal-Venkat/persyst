# Persyst backend (FastAPI)

## First-time setup (Windows, no Docker needed)

```powershell
cd backend
uv sync                                   # Python 3.12 + deps into .venv
uv run python scripts/dev_db.py           # embedded Postgres 16 + roles + DB, writes .env
uv run alembic upgrade head               # create tables, RLS policies, grants
uv run uvicorn app.main:create_app --factory --reload
```

- API docs: http://127.0.0.1:8000/api/v1/docs
- `dev_db.py` also seeds a sample customer database **demo_shop** (customers, products, orders, order_items). Connect to it from Persyst with the host/port it prints, user `demo_reader`, password `demo-reader-pw`, SSL mode `disable`.
- Platform (staff) console login: `uv run python scripts/create_platform_admin.py --email you@persyst.local --name "You"`, then `POST /api/v1/platform/auth/login`.
- Dev emails (invites, resets, Tenant ID) are printed to the server console.
- Stop the dev database: `uv run python scripts/dev_db.py --stop` (its data lives in `%LOCALAPPDATA%\persyst\devdb`, outside OneDrive).
- Have Docker or your own Postgres? Skip `dev_db.py`, create the roles/DB with `app/db/bootstrap.py` and set the URLs in `.env` (see `.env.example`).

## Checks

```powershell
uv run pytest -q          # spins up its own throwaway Postgres; ~25s
uv run ruff check . ; uv run ruff format --check . ; uv run mypy app
```

## How tenancy is enforced
- Two DB roles: `persyst_owner` (migrations, BYPASSRLS) and `persyst_app` (the API, subject to RLS).
- Every tenant-owned table has `ENABLE` + `FORCE ROW LEVEL SECURITY` with policy `tenant_id = persyst_current_tenant()`.
- `app/db/session.py` sets `app.tenant_id` at the start of **every** transaction from `session.info["tenant_id"]`; unset means no rows visible and no writes allowed.
- Pre-login lookups go only through `persyst_resolve_tenant()` and `persyst_tenant_codes_for_email()` (SECURITY DEFINER, minimal columns).
- `tests/test_isolation.py` proves it at both the API and raw-SQL level.

## Connectors (M1)
- **Engines** (`app/connectors/engines/`) are code for a family of systems; currently `sql` (Postgres + MySQL drivers).
- **Presets** (`app/connectors/presets/*.yaml`) are catalog entries on an engine. Adding Supabase-style variants or flipping a "coming soon" entry is a YAML change, validated at startup.
- **Secrets** are AES-256-GCM encrypted with a per-tenant data key, which is wrapped by `PERSYST_MASTER_KEY` (KMS later). Each ciphertext is bound to its tenant and source.
- **Network guard:** every customer host is resolved and checked. Metadata, link-local and private ranges are blocked; private ranges are allowed only in dev via `PERSYST_CONNECTOR_ALLOW_PRIVATE_HOSTS`. Connections then go to the pinned IP.
- **Customer I/O:** discovery sessions run `default_transaction_read_only=on` with a statement timeout. No customer call happens inside an open control-plane transaction.

## Chat (M2)
Set these in `.env` to enable chat (check OpenAI's model list for a current tool-calling model):
```
PERSYST_OPENAI_API_KEY=sk-...
PERSYST_LLM_MODEL_PRIMARY=<model id>
PERSYST_LLM_PRICE_INPUT_PER_MTOK=<usd>     # optional, for cost estimates
PERSYST_LLM_PRICE_OUTPUT_PER_MTOK=<usd>
```

Flow:
1. `POST /api/v1/conversations` to create a conversation.
2. `POST /api/v1/conversations/{id}/messages {"text": "..."}` streams Server-Sent Events.
3. `GET .../messages` returns the history with result previews.
4. `GET /api/v1/tool-executions/{id}/rows` pages through results; `.../export.csv` downloads them.

Every AI-written query is checked by `app/connectors/guards/sql_validator.py`, then run in a READ ONLY transaction with a timeout and row cap. Results are stored encrypted with the company's key.

## Layout
`app/core` config, errors, logging (secret scrubbing), security, rate limits, email, team notifications ·
`app/db` engine/session, roles, bootstrap · `app/tenancy` Tenant ID + tenant ·
`app/identity` registration, login, sessions, recovery, invitations, users · `app/audit` audit log ·
`migrations/` Alembic · `tests/`
