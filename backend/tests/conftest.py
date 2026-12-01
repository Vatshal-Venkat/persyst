"""Test fixtures: a real PostgreSQL (embedded via pgserver, or PERSYST_TEST_ADMIN_URL),
roles + fresh database, migrations, and an app wired to the RLS-restricted app role."""

from __future__ import annotations

import asyncio
import os
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings
from app.core.email import MemoryEmailSender
from app.db.bootstrap import bootstrap_database, drop_database
from app.main import create_app

BACKEND = Path(__file__).resolve().parents[1]
OWNER_PW = "owner_test_pw"
APP_PW = "app_test_pw"
PLATFORM_PW = "platform_test_pw"
TABLES = (
    "tenants, users, invitations, auth_sessions, password_resets, audit_events, tenant_keys, "
    "data_sources, schema_snapshots, exposure_objects, source_access, connector_requests, "
    "connector_request_groups, notifications, platform_admins, conversations, messages, "
    "tool_executions, llm_usage, source_files"
)
STRONG_PASSWORD = "correct-horse-battery-staple"
TEST_MASTER_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="  # bytes 0..31, tests only


@dataclass(frozen=True)
class DbUrls:
    app: str
    owner: str
    platform: str
    host: str
    port: int


@pytest.fixture(scope="session")
def pg_admin_url() -> Iterator[str]:
    url = os.environ.get("PERSYST_TEST_ADMIN_URL")
    if url:
        yield url
        return
    import pgserver  # type: ignore[import-untyped]

    server = pgserver.get_server(tempfile.mkdtemp(prefix="persyst-pg-"), cleanup_mode="delete")
    try:
        yield server.get_uri()
    finally:
        server.cleanup()


def _in_thread(fn: Callable[[], Any]) -> Any:
    """Run blocking/asyncio.run-based setup off the (possibly running) test event loop."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn).result()


@pytest.fixture(scope="session")
def db_urls(pg_admin_url: str) -> Iterator[DbUrls]:
    db_name = f"persyst_test_{uuid.uuid4().hex[:8]}"
    base = pg_admin_url.replace("postgresql://", "").split("@", 1)[1].rsplit("/", 1)[0]
    host, _, port = base.rpartition(":")
    urls = DbUrls(
        app=f"postgresql+asyncpg://persyst_app:{APP_PW}@{base}/{db_name}",
        owner=f"postgresql+asyncpg://persyst_owner:{OWNER_PW}@{base}/{db_name}",
        platform=f"postgresql+asyncpg://persyst_platform:{PLATFORM_PW}@{base}/{db_name}",
        host=host,
        port=int(port),
    )

    def setup() -> None:
        asyncio.run(
            bootstrap_database(
                pg_admin_url,
                db_name,
                owner_password=OWNER_PW,
                app_password=APP_PW,
                platform_password=PLATFORM_PW,
            )
        )
        cfg = Config(str(BACKEND / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND / "migrations"))
        cfg.set_main_option("sqlalchemy.url", urls.owner)
        command.upgrade(cfg, "head")

    _in_thread(setup)
    yield urls
    _in_thread(lambda: asyncio.run(drop_database(pg_admin_url, db_name)))


@pytest.fixture(scope="session")
async def platform_engine(db_urls: DbUrls) -> AsyncIterator[AsyncEngine]:
    """Raw connection as the platform role, for privilege tests."""
    engine = create_async_engine(db_urls.platform)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
def settings(db_urls: DbUrls) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        env="test",
        database_url=db_urls.app,
        database_migration_url=db_urls.owner,
        jwt_secret="test-secret-" + "x" * 40,  # type: ignore[arg-type]
        cookie_secure=False,
        email_backend="memory",
        public_app_url="http://app.test",
        platform_database_url=db_urls.platform,
        master_key=TEST_MASTER_KEY,  # type: ignore[arg-type]
        # The "customer" databases in tests live on this machine without TLS.
        connector_allow_private_hosts=True,
        connector_require_tls=False,
        egress_ips=["203.0.113.10"],
    )


@pytest.fixture(scope="session")
async def app(settings: Settings) -> AsyncIterator[Any]:
    application = create_app(settings)
    yield application
    await application.state.db.dispose()
    await application.state.platform_db.dispose()


@pytest.fixture(scope="session")
async def owner_engine(db_urls: DbUrls) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(db_urls.owner)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
async def app_engine(db_urls: DbUrls) -> AsyncIterator[AsyncEngine]:
    """Raw connection as the RLS-restricted app role, for isolation tests."""
    engine = create_async_engine(db_urls.app)
    yield engine
    await engine.dispose()


@pytest.fixture
async def clean_db(app: Any, owner_engine: AsyncEngine) -> None:
    async with owner_engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    app.state.limiter.reset()
    app.state.email.outbox.clear()
    app.state.secret_box.cache.clear()
    app.state.llm = None  # tests install a ScriptedProvider when they need one


# ---------------------------------------------------------------- a fake "customer" database

CUSTOMER_DB = "acme_sales"
CUSTOMER_SQL = """
CREATE TABLE customers (id serial PRIMARY KEY, name text NOT NULL, email text, region text);
CREATE TABLE orders (id serial PRIMARY KEY, customer_id int REFERENCES customers(id),
                     amount numeric(12,2) NOT NULL, ordered_at date NOT NULL);
CREATE VIEW order_totals AS SELECT customer_id, sum(amount) AS total FROM orders GROUP BY 1;
CREATE SCHEMA internal;
CREATE TABLE internal.audit_trail (id serial PRIMARY KEY, note text);
INSERT INTO customers (name, email, region) VALUES ('Ada', 'ada@x.com', 'EU'), ('Lin', 'lin@x.com', 'APAC');
INSERT INTO orders (customer_id, amount, ordered_at) VALUES (1, 120.50, '2026-10-02'), (2, 80, '2026-10-05');
"""


@dataclass(frozen=True)
class CustomerDb:
    host: str
    port: int
    database: str
    reader: str  # SELECT-only
    writer: str  # can INSERT into orders


@pytest.fixture(scope="session")
def customer_db(pg_admin_url: str, db_urls: DbUrls) -> Iterator[CustomerDb]:
    import asyncpg

    async def setup() -> None:
        admin = await asyncpg.connect(pg_admin_url)
        try:
            await admin.execute(f"DROP DATABASE IF EXISTS {CUSTOMER_DB} WITH (FORCE)")
            await admin.execute(f"CREATE DATABASE {CUSTOMER_DB}")
            for role in ("acme_reader", "acme_writer"):
                if not await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname=$1", role):
                    await admin.execute(f"CREATE ROLE {role} LOGIN PASSWORD 'pw-{role}'")
        finally:
            await admin.close()
        base = pg_admin_url.rsplit("/", 1)[0]
        conn = await asyncpg.connect(f"{base}/{CUSTOMER_DB}")
        try:
            await conn.execute(CUSTOMER_SQL)
            await conn.execute(
                "GRANT USAGE ON SCHEMA public TO acme_reader, acme_writer;"
                "GRANT SELECT ON customers, orders, order_totals TO acme_reader, acme_writer;"
                "GRANT INSERT ON orders TO acme_writer;"
            )
        finally:
            await conn.close()

    _in_thread(lambda: asyncio.run(setup()))
    yield CustomerDb(db_urls.host, db_urls.port, CUSTOMER_DB, "acme_reader", "acme_writer")


@pytest.fixture(autouse=True)
def _clean_state(request: pytest.FixtureRequest) -> None:
    """Every DB-backed test starts from empty tables, a fresh limiter and an empty outbox.
    Pure unit tests don't touch the database at all."""
    if {"app", "app_engine", "owner_engine", "platform_engine"} & set(request.fixturenames):
        request.getfixturevalue("clean_db")


@pytest.fixture
def outbox(app: Any) -> MemoryEmailSender:
    sender: MemoryEmailSender = app.state.email
    return sender


def make_client(app: Any) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture
async def client(app: Any) -> AsyncIterator[AsyncClient]:
    async with make_client(app) as c:
        yield c


# ---------------------------------------------------------------- helpers


def use_csrf(client: AsyncClient, body: dict[str, Any]) -> None:
    client.headers["X-CSRF-Token"] = body["csrf_token"]


async def register(
    client: AsyncClient,
    *,
    company: str = "Acme",
    username: str = "alice",
    email: str | None = None,
    password: str = STRONG_PASSWORD,
    full_name: str = "Alice Admin",
) -> dict[str, Any]:
    resp = await client.post(
        "/api/v1/auth/register",
        json={
            "company_name": company,
            "full_name": full_name,
            "email": email or f"{username}@{company.lower().replace(' ', '')}.com",
            "username": username,
            "password": password,
        },
    )
    assert resp.status_code == 201, resp.text
    body: dict[str, Any] = resp.json()
    use_csrf(client, body)
    return body


async def login(
    client: AsyncClient, tenant_id: str, username: str, password: str = STRONG_PASSWORD
) -> Any:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"tenant_id": tenant_id, "username": username, "password": password},
    )
    if resp.status_code == 200:
        use_csrf(client, resp.json())
    return resp
