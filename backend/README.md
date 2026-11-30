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

## Layout
`app/core` config, errors, logging (secret scrubbing), security, rate limits, email, team notifications ·
`app/db` engine/session, roles, bootstrap · `app/tenancy` Tenant ID + tenant ·
`app/identity` registration, login, sessions, recovery, invitations, users · `app/audit` audit log ·
`migrations/` Alembic · `tests/`
