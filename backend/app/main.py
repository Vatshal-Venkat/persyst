"""App factory.

Run with:  uv run uvicorn app.main:app --reload
Or:        uv run uvicorn app.main:create_app --factory --reload
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.router import api_router
from app.connectors import catalog
from app.core.body_limit import DEFAULT_MAX_BYTES, BodyLimitMiddleware
from app.core.config import Settings, get_settings
from app.core.crypto import build_key_provider
from app.core.email import build_email_sender
from app.core.errors import install_error_handlers
from app.core.logging import RequestContextMiddleware, configure_logging
from app.core.metrics import MetricsMiddleware
from app.core.notify import TeamNotifier
from app.core.ratelimit import InMemoryRateLimiter
from app.db.session import Database
from app.llm.factory import build_provider
from app.sources.keyring import SecretBox

API_PREFIX = "/api/v1"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    catalog.presets()  # validate every preset YAML at startup (fail fast)
    db = Database(settings.database_url)
    platform_db = (
        Database(settings.platform_database_url, pool_size=2, max_overflow=2)
        if settings.platform_database_url
        else None
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await db.dispose()
        if platform_db is not None:
            await platform_db.dispose()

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
    app.state.platform_db = platform_db
    app.state.secret_box = SecretBox(build_key_provider(settings))
    app.state.llm = build_provider(settings)
    app.state.limiter = InMemoryRateLimiter()
    app.state.email = build_email_sender(settings)
    app.state.notifier = TeamNotifier(settings, app.state.email)

    install_error_handlers(app)
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        BodyLimitMiddleware,
        upload_max_bytes=settings.files_max_upload_mb * 1024 * 1024 + 64 * 1024,  # + form overhead
        default_max_bytes=DEFAULT_MAX_BYTES,
    )
    app.include_router(api_router, prefix=API_PREFIX)
    return app


# Module-level `app` so `uvicorn app.main:app` works. It's created on first access (PEP 562),
# not at import time, so importing this module has no side effects and tests that call
# create_app() directly are unaffected.
_default_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    global _default_app
    if name == "app":
        if _default_app is None:
            _default_app = create_app()
        return _default_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
