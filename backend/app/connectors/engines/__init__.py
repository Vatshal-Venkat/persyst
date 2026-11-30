"""Engine registry."""

from __future__ import annotations

from app.connectors.engines.sql.engine import SqlEngine
from app.connectors.sdk import Engine

ENGINES: dict[str, Engine] = {engine.key: engine for engine in (SqlEngine(),)}


def get_engine(key: str) -> Engine | None:
    return ENGINES.get(key)
