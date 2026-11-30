"""App factory. Run with:  uv run uvicorn app.main:create_app --factory --reload"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.router import api_router
from app.core.config import Settings, get_settings
from app.core.email import build_email_sender
from app.core.errors import install_error_handlers
from app.core.logging import RequestContextMiddleware, configure_logging
from app.core.notify import TeamNotifier
from app.core.ratelimit import InMemoryRateLimiter
from app.db.session import Database

API_PREFIX = "/api/v1"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    db = Database(settings.database_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await db.dispose()

    show_docs = settings.env != "prod"
    app = FastAPI(
        title="Persyst API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=f"{API_PREFIX}/docs" if show_docs else None,
        redoc_url=None,
        openapi_url=f"{API_PREFIX}/openapi.json" if show_docs else None,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.limiter = InMemoryRateLimiter()
    app.state.email = build_email_sender(settings)
    app.state.notifier = TeamNotifier(settings, app.state.email)

    install_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(api_router, prefix=API_PREFIX)
    return app
