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
TABLES = "tenants, users, invitations, auth_sessions, password_resets, audit_events"
STRONG_PASSWORD = "correct-horse-battery-staple"


@dataclass(frozen=True)
class DbUrls:
    app: str
    owner: str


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
    urls = DbUrls(
        app=f"postgresql+asyncpg://persyst_app:{APP_PW}@{base}/{db_name}",
        owner=f"postgresql+asyncpg://persyst_owner:{OWNER_PW}@{base}/{db_name}",
    )

    def setup() -> None:
        asyncio.run(
            bootstrap_database(pg_admin_url, db_name, owner_password=OWNER_PW, app_password=APP_PW)
        )
        cfg = Config(str(BACKEND / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND / "migrations"))
        cfg.set_main_option("sqlalchemy.url", urls.owner)
        command.upgrade(cfg, "head")

    _in_thread(setup)
    yield urls
    _in_thread(lambda: asyncio.run(drop_database(pg_admin_url, db_name)))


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
    )


@pytest.fixture(scope="session")
async def app(settings: Settings) -> AsyncIterator[Any]:
    application = create_app(settings)
    yield application
    await application.state.db.dispose()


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


@pytest.fixture(autouse=True)
def _clean_state(request: pytest.FixtureRequest) -> None:
    """Every DB-backed test starts from empty tables, a fresh limiter and an empty outbox.
    Pure unit tests don't touch the database at all."""
    if {"app", "app_engine", "owner_engine"} & set(request.fixturenames):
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
