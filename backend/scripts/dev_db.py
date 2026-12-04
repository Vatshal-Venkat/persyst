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
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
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


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        # Fixed command; the only input is an integer pid from Postgres's own lock file.
        out = subprocess.run(  # noqa: S603
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        return "postgres" in (out or "").lower()
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _clear_stale_pid() -> None:
    """A Postgres that died uncleanly (closed terminal, reboot) leaves postmaster.pid behind.
    pgserver then trusts it and connects to a port nobody listens on. Move it aside."""
    pid_file = DATA_DIR / "postmaster.pid"
    if not pid_file.exists():
        return
    try:
        pid = int(pid_file.read_text(encoding="utf-8").splitlines()[0])
    except (ValueError, IndexError, OSError):
        pid = -1
    if pid > 0 and _pid_alive(pid):
        return
    pid_file.replace(DATA_DIR / f"postmaster.pid.stale-{int(time.time())}")
    print("Removed a stale lock file from a Postgres that didn't shut down cleanly.")


def _wait_until_ready(timeout: float = 180) -> bool:
    """After an unclean shutdown Postgres runs crash recovery, which can outlast pg_ctl's 10s."""
    log = DATA_DIR / "log"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            tail = log.read_text(encoding="utf-8", errors="replace")[-2000:]
        except OSError:
            tail = ""
        if any("ready to accept connections" in line for line in tail.splitlines()[-3:]):
            return True
        time.sleep(2)
    return False


def _start_server(pgserver: Any) -> Any:
    try:
        return pgserver.get_server(DATA_DIR, cleanup_mode=None)
    except subprocess.TimeoutExpired:
        print("Postgres is recovering from an unclean shutdown; waiting for it...")
        if not _wait_until_ready():
            raise SystemExit(f"Postgres didn't become ready. Check {DATA_DIR / 'log'}.") from None
        # pgserver cached the half-started instance; forget it so the retry attaches to the
        # server that has now finished recovery.
        pgserver.postgres_server.PostgresServer._instances.clear()
        return pgserver.get_server(DATA_DIR, cleanup_mode=None)


def main() -> None:
    import pgserver  # type: ignore[import-untyped]

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if "--stop" not in sys.argv:
        _clear_stale_pid()
    server = _start_server(pgserver)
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
