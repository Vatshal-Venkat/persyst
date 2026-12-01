"""Start a local PostgreSQL (embedded via pgserver), create roles + database, write .env.

Usage (from backend/):
    uv run python scripts/dev_db.py           # start / reuse, then print URLs
    uv run python scripts/dev_db.py --stop    # stop the server

The data directory lives outside OneDrive/the repo: %LOCALAPPDATA%/persyst/devdb.
If you have Docker or a local Postgres instead, skip this and set the URLs in .env yourself.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.crypto import generate_master_key
from app.db.bootstrap import bootstrap_database

BACKEND = Path(__file__).resolve().parents[1]
ENV_FILE = BACKEND / ".env"
# PERSYST_DEVDB_DIR lets you start a fresh database if the old one is locked by leftover processes.
DATA_DIR = (
    Path(os.environ["PERSYST_DEVDB_DIR"])
    if os.environ.get("PERSYST_DEVDB_DIR")
    else Path(os.environ.get("LOCALAPPDATA", Path.home())) / "persyst" / "devdb-2"
)
DB_NAME = "persyst"
OWNER_PW = "persyst_owner_dev"
APP_PW = "persyst_app_dev"
PLATFORM_PW = "persyst_platform_dev"


def _read_env() -> dict[str, str]:
    if not ENV_FILE.exists():
        return {}
    out: dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


def _write_env(values: dict[str, str]) -> None:
    ENV_FILE.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")


DEMO_DB = "demo_shop"
DEMO_USER = "demo_reader"
DEMO_PW = "demo-reader-pw"
DEMO_SQL = """
CREATE TABLE customers (id serial PRIMARY KEY, name text NOT NULL, email text, region text,
                        signed_up date NOT NULL);
CREATE TABLE products (id serial PRIMARY KEY, name text NOT NULL, category text,
                       price numeric(10,2) NOT NULL);
CREATE TABLE orders (id serial PRIMARY KEY, customer_id int REFERENCES customers(id),
                     ordered_at date NOT NULL, status text NOT NULL);
CREATE TABLE order_items (order_id int REFERENCES orders(id),
                          product_id int REFERENCES products(id),
                          quantity int NOT NULL, unit_price numeric(10,2) NOT NULL);
INSERT INTO customers (name, email, region, signed_up)
SELECT 'Customer ' || g, 'c' || g || '@example.com',
       (ARRAY['EU','NA','APAC','LATAM'])[1 + g % 4], date '2026-01-01' + (g % 300)
FROM generate_series(1, 200) g;
INSERT INTO products (name, category, price)
SELECT 'Product ' || g, (ARRAY['Hardware','Software','Services'])[1 + g % 3], 10 + (g * 7) % 490
FROM generate_series(1, 40) g;
INSERT INTO orders (customer_id, ordered_at, status)
SELECT 1 + (g * 13) % 200, date '2026-01-01' + (g % 330),
       (ARRAY['paid','paid','paid','refunded','pending'])[1 + g % 5]
FROM generate_series(1, 2000) g;
INSERT INTO order_items (order_id, product_id, quantity, unit_price)
SELECT o.id, 1 + (o.id * 7) % 40, 1 + o.id % 4, p.price
FROM orders o JOIN products p ON p.id = 1 + (o.id * 7) % 40;
"""


async def seed_demo_shop(admin_uri: str) -> None:
    """A small 'customer' database to practise connecting to (idempotent)."""
    import asyncpg

    admin = await asyncpg.connect(admin_uri)
    try:
        if await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", DEMO_DB):
            return
        await admin.execute(f"CREATE DATABASE {DEMO_DB}")
        if not await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", DEMO_USER):
            await admin.execute(f"CREATE ROLE {DEMO_USER} LOGIN PASSWORD '{DEMO_PW}'")
    finally:
        await admin.close()
    conn = await asyncpg.connect(admin_uri.rsplit("/", 1)[0] + f"/{DEMO_DB}")
    try:
        await conn.execute(DEMO_SQL)
        await conn.execute(
            f"GRANT USAGE ON SCHEMA public TO {DEMO_USER};"
            f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {DEMO_USER};"
        )
    finally:
        await conn.close()


def main() -> None:
    import pgserver  # type: ignore[import-untyped]

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    server = pgserver.get_server(DATA_DIR, cleanup_mode=None)
    if "--stop" in sys.argv:
        server.cleanup()
        print("Stopped dev Postgres.")
        return

    admin_uri = server.get_uri()
    asyncio.run(
        bootstrap_database(
            admin_uri,
            DB_NAME,
            owner_password=OWNER_PW,
            app_password=APP_PW,
            platform_password=PLATFORM_PW,
        )
    )
    asyncio.run(seed_demo_shop(admin_uri))
    parts = urlsplit(admin_uri)
    hostport = f"{parts.hostname}:{parts.port}"

    def url(role: str, pw: str) -> str:
        return f"postgresql+asyncpg://{role}:{pw}@{hostport}/{DB_NAME}"

    env = _read_env()
    env.setdefault("PERSYST_ENV", "dev")
    env["PERSYST_DATABASE_URL"] = url("persyst_app", APP_PW)
    env["PERSYST_DATABASE_MIGRATION_URL"] = url("persyst_owner", OWNER_PW)
    env["PERSYST_PLATFORM_DATABASE_URL"] = url("persyst_platform", PLATFORM_PW)
    env.setdefault("PERSYST_JWT_SECRET", secrets.token_urlsafe(48))
    env.setdefault("PERSYST_MASTER_KEY", generate_master_key())
    env.setdefault("PERSYST_COOKIE_SECURE", "false")
    env.setdefault("PERSYST_EMAIL_BACKEND", "console")
    env.setdefault("PERSYST_PUBLIC_APP_URL", "http://localhost:5173")
    # Dev only: let connectors reach databases on this machine, without TLS.
    env.setdefault("PERSYST_CONNECTOR_ALLOW_PRIVATE_HOSTS", "true")
    env.setdefault("PERSYST_CONNECTOR_REQUIRE_TLS", "false")
    env.setdefault("PERSYST_CONNECTOR_ALLOW_HTTP", "true")  # local REST/MCP test servers
    _write_env(env)

    print(f"Dev Postgres running at {hostport} (data: {DATA_DIR})")
    print(
        f"Sample customer DB to connect from Persyst: host {parts.hostname}, port {parts.port}, "
        f"database {DEMO_DB}, user {DEMO_USER}, password {DEMO_PW}, SSL mode 'disable'"
    )
    print(f"Wrote {ENV_FILE}")
    print(
        "Next: uv run alembic upgrade head && uv run uvicorn app.main:create_app --factory --reload"
    )


if __name__ == "__main__":
    main()
