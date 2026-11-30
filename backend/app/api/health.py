from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text

router = APIRouter(tags=["health"])


class Health(BaseModel):
    status: Literal["up", "degraded", "down"]
    database: Literal["up", "down"] | None = None


@router.get("/healthz")
async def healthz() -> Health:
    """Liveness: the process is running."""
    return Health(status="up")


@router.get("/readyz", response_model=Health)
async def readyz(request: Request) -> JSONResponse:
    """Readiness: dependencies reachable. Drives the UI status orb."""
    try:
        async with request.app.state.db.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return JSONResponse(Health(status="up", database="up").model_dump())
    except Exception:
        return JSONResponse(Health(status="down", database="down").model_dump(), status_code=503)
