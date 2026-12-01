from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.core.errors import not_found
from app.core.metrics import METRICS

router = APIRouter(tags=["health"])


class Health(BaseModel):
    status: Literal["up", "degraded", "down"]
    database: Literal["up", "down"] | None = None
    # Whether chat has an LLM provider configured. Config check only: no call to the provider.
    llm: Literal["configured", "demo", "not_configured"] | None = None


def _llm_state(request: Request) -> Literal["configured", "demo", "not_configured"]:
    if request.app.state.llm is None:
        return "not_configured"
    if request.app.state.settings.llm_provider == "demo":
        return "demo"
    return "configured"


@router.get("/healthz", response_model=Health, response_model_exclude={"llm"})
async def healthz() -> Health:
    """Liveness: the process is running (no dependency checks)."""
    return Health(status="up")


@router.get("/readyz", response_model=Health)
async def readyz(request: Request) -> JSONResponse:
    """Readiness: dependencies reachable. Drives the UI status orb.

    DB down -> 503 (take the task out of the load balancer). LLM not configured -> 200
    "degraded": everything but chat works, so the task should still serve traffic.
    """
    llm = _llm_state(request)
    try:
        async with request.app.state.db.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(
            Health(status="down", database="down", llm=llm).model_dump(), status_code=503
        )
    status: Literal["up", "degraded"] = "up" if llm != "not_configured" else "degraded"
    return JSONResponse(Health(status=status, database="up", llm=llm).model_dump())


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request) -> PlainTextResponse:
    """Prometheus text format. Only when PERSYST_METRICS_ENABLED=true (404 otherwise)."""
    if not request.app.state.settings.metrics_enabled:
        raise not_found()
    return PlainTextResponse(
        METRICS.render(), media_type="text/plain; version=0.0.4; charset=utf-8"
    )
